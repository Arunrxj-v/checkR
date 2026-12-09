import { useEffect, useState } from "react";

import { Modal } from "@/components/ui/Modal";
import { Icon } from "@/components/ui/Icon";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { canApplyExtraction } from "@/lib/extraction";
import { formatConfidence } from "@/lib/format";
import type { RubricDraft, RubricExtraction } from "@/lib/types";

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

export function RubricExtractionReview({
  open,
  extraction,
  hasExistingQuestions,
  pending,
  onClose,
  onApply,
  onDiscard,
}: {
  open: boolean;
  extraction: RubricExtraction | null;
  hasExistingQuestions: boolean;
  pending: boolean;
  onClose: () => void;
  onApply: (
    draft: RubricDraft,
    options: { acceptWarnings: boolean; replaceExisting: boolean },
  ) => void;
  onDiscard: () => void;
}) {
  const [draft, setDraft] = useState<RubricDraft | null>(extraction?.draft ?? null);
  const [acceptWarnings, setAcceptWarnings] = useState(false);
  const [replaceConfirmed, setReplaceConfirmed] = useState(false);

  useEffect(() => {
    setDraft(extraction?.draft ?? null);
    setAcceptWarnings(false);
    setReplaceConfirmed(false);
  }, [extraction?.id, extraction?.draft]);

  if (!extraction || !draft) return null;
  const validation = extraction.validation;
  const gate = canApplyExtraction({
    validation,
    acceptWarnings,
    hasExistingQuestions,
    replaceConfirmed,
  });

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
          <button type="button" className="btn-secondary px-space-md py-1.5 text-label-md" onClick={onDiscard} disabled={pending}>
            Discard draft
          </button>
          <button
            type="button"
            className="btn-primary px-space-md py-1.5 text-label-md"
            onClick={() =>
              onApply(draft, { acceptWarnings, replaceExisting: replaceConfirmed })
            }
            disabled={!gate.enabled || pending}
            title={gate.reason ?? "Apply this draft and leave the rubric unlocked"}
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
          <span className="font-mono text-label-sm text-outline">
            {validation?.computed_total_marks ?? 0} marks computed
          </span>
          <span className="font-mono text-label-sm text-outline">
            confidence {formatConfidence(extraction.confidence)}
          </span>
          <span className="font-mono text-label-sm text-outline">
            {extraction.provider ?? "—"} · {extraction.model ?? "—"} · {extraction.prompt_version ?? "—"}
          </span>
        </div>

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
              <p className="mt-space-sm border-l-2 border-outline-variant pl-2 font-reading text-label-sm text-on-surface-variant">
                Source excerpt: “{question.source.excerpt}”
              </p>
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
                        <p className="w-full font-mono text-[10px] text-outline">
                          {criterion.source
                            ? `source ${criterion.source.document} p.${criterion.source.page}: “${criterion.source.excerpt}”`
                            : "no criterion source reference"}
                        </p>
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
