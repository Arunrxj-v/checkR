import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";

import { useCrumbs } from "@/components/layout/AppShell";
import { PageContainer, PageHeader } from "@/components/layout/PageHeader";
import { EmptyState } from "@/components/ui/EmptyState";
import { Icon } from "@/components/ui/Icon";
import { Modal } from "@/components/ui/Modal";
import { ProgressBar } from "@/components/ui/ProgressBar";
import { Skeleton, Spinner } from "@/components/ui/Spinner";
import { useToast } from "@/components/ui/Toaster";
import { studentResultApi } from "@/lib/api";
import { formatDateTime, formatMark, formatPercent } from "@/lib/format";
import type { StudentResult } from "@/lib/types";

import { errorText } from "./ExamsPage";

export function MyResultsPage() {
  useCrumbs([{ label: "My Results" }]);
  const { notify } = useToast();
  const [requestTarget, setRequestTarget] = useState<StudentResult | null>(null);
  const [reason, setReason] = useState("");
  const [formError, setFormError] = useState<string | null>(null);

  const resultsQuery = useQuery({
    queryKey: ["my-results"],
    queryFn: ({ signal }) => studentResultApi.list(signal),
  });

  const revaluation = useMutation({
    mutationFn: ({ examId, text }: { examId: string; text: string }) =>
      studentResultApi.requestRevaluation(examId, text),
    onSuccess: () => {
      notify("Revaluation requested", {
        tone: "verified",
        detail: "The examination cell will review your request.",
      });
      setRequestTarget(null);
      setReason("");
      setFormError(null);
    },
    onError: (err) => {
      const detail = errorText(err);
      setFormError(detail);
      notify("Could not request revaluation", { tone: "review", detail });
    },
  });

  const results = resultsQuery.data ?? [];

  return (
    <PageContainer>
      <PageHeader
        title="My Results"
        description="Published outcomes for your examinations. Marks appear here only after the examination cell publishes them."
      />

      {resultsQuery.isLoading ? (
        <div className="grid grid-cols-1 gap-space-md lg:grid-cols-2">
          {Array.from({ length: 3 }).map((_, index) => (
            <Skeleton key={index} className="h-44 w-full" />
          ))}
        </div>
      ) : resultsQuery.isError ? (
        <EmptyState
          icon="error"
          title="Results unavailable"
          description={errorText(resultsQuery.error)}
        />
      ) : results.length === 0 ? (
        <EmptyState
          icon="school"
          title="No published results"
          description="Your results will appear here once an examination has been reviewed and published. Check back after the examination cell announces the result date."
        />
      ) : (
        <div className="grid grid-cols-1 gap-space-md lg:grid-cols-2">
          {results.map((result) => (
            <article
              key={result.exam_id}
              className="flex flex-col gap-space-md rounded border border-outline-variant bg-surface-container-lowest p-space-md"
            >
              <div className="flex items-start justify-between gap-space-sm">
                <div className="min-w-0">
                  <h2 className="[overflow-wrap:anywhere] font-display text-headline-sm font-semibold text-primary">
                    {result.exam_title}
                  </h2>
                  <p className="mt-0.5 font-mono text-label-sm text-on-surface-variant">
                    Roll {result.student_roll ?? "—"}
                  </p>
                </div>
                <span className="rounded border border-verified-border bg-verified-bg px-1.5 py-0.5 font-mono text-[10px] uppercase tracking-[0.08em] text-verified-fg">
                  Published
                </span>
              </div>

              <div className="flex items-end justify-between gap-space-md border-y border-outline-variant py-space-sm">
                <div>
                  <div className="text-label-sm uppercase tracking-wider text-outline">Total</div>
                  <div className="font-mono text-headline-xl font-semibold tnum text-primary">
                    {formatMark(result.total_marks)}
                    <span className="text-headline-sm text-outline"> / {formatMark(result.max_marks)}</span>
                  </div>
                </div>
                <div className="text-right">
                  <div className="text-label-sm uppercase tracking-wider text-outline">Percentage</div>
                  <div className="font-mono text-headline-sm font-semibold tnum text-secondary">
                    {formatPercent(result.percentage)}
                  </div>
                </div>
              </div>

              <ProgressBar
                value={result.percentage ?? 0}
                tone="verified"
                height="h-1.5"
              />

              <div className="flex flex-wrap items-center justify-between gap-space-sm">
                <span className="font-mono text-label-sm text-outline">
                  Published {formatDateTime(result.published_at)}
                </span>
                <button
                  type="button"
                  className="btn-secondary px-space-md py-1.5 text-label-md"
                  onClick={() => {
                    setRequestTarget(result);
                    setReason("");
                    setFormError(null);
                  }}
                >
                  <Icon name="history_edu" className="text-[16px]" /> Request revaluation
                </button>
              </div>
            </article>
          ))}
        </div>
      )}

      <Modal
        open={Boolean(requestTarget)}
        onClose={() => {
          setRequestTarget(null);
          setReason("");
          setFormError(null);
        }}
        title="Request revaluation"
        description={
          requestTarget
            ? `Explain why ${requestTarget.exam_title} should be looked at again.`
            : undefined
        }
        footer={
          <>
            <button
              type="button"
              className="btn-secondary px-space-md py-1.5 text-label-md"
              onClick={() => {
                setRequestTarget(null);
                setReason("");
                setFormError(null);
              }}
            >
              Cancel
            </button>
            <button
              type="button"
              className="btn-primary px-space-md py-1.5 text-label-md"
              onClick={() =>
                requestTarget &&
                revaluation.mutate({ examId: requestTarget.exam_id, text: reason.trim() })
              }
              disabled={revaluation.isPending || reason.trim().length < 3}
            >
              {revaluation.isPending ? (
                <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />
              ) : null}
              Send request
            </button>
          </>
        }
      >
        <label className="flex flex-col gap-1 text-label-md text-on-surface-variant">
          Reason for revaluation
          <textarea
            className="field"
            rows={4}
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            placeholder="Which question or mark should be reviewed, and why?"
          />
        </label>
        <p className="mt-1 text-label-sm text-outline">
          At least 3 characters. Requests are only accepted within the revaluation window.
        </p>
        {formError ? (
          <p className="mt-space-sm rounded border border-critical-border bg-critical-bg px-space-sm py-1.5 text-body-sm text-critical-fg">
            {formError}
          </p>
        ) : null}
      </Modal>
    </PageContainer>
  );
}
