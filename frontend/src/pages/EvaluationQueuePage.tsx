import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";

import { useCrumbs } from "@/components/layout/AppShell";
import { PageContainer, PageHeader } from "@/components/layout/PageHeader";
import { EmptyState } from "@/components/ui/EmptyState";
import { Icon } from "@/components/ui/Icon";
import { ProgressBar } from "@/components/ui/ProgressBar";
import { Skeleton } from "@/components/ui/Spinner";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { useToast } from "@/components/ui/Toaster";
import { reviewApi } from "@/lib/api";
import { pluralize } from "@/lib/format";
import { scriptLabel, scriptTone } from "@/lib/status";
import type { ReviewQueueItem } from "@/lib/types";

import { errorText } from "./ExamsPage";

type QueueFilter = "all" | "ready_for_review" | "teacher_review";

const FILTERS: Array<{ key: QueueFilter; label: string }> = [
  { key: "all", label: "All assigned" },
  { key: "ready_for_review", label: "Awaiting decision" },
  { key: "teacher_review", label: "In review" },
];

export function EvaluationQueuePage() {
  useCrumbs([{ label: "Evaluation" }]);
  const [searchParams, setSearchParams] = useSearchParams();
  const examFilter = searchParams.get("exam") ?? "";
  const [filter, setFilter] = useState<QueueFilter>("all");
  const queryClient = useQueryClient();
  const { notify } = useToast();

  const queueQuery = useQuery({
    queryKey: ["reviews", "queue"],
    queryFn: ({ signal }) => reviewApi.queue(signal),
    refetchInterval: 15_000,
  });

  const submitMutation = useMutation({
    mutationFn: (submissionId: string) => reviewApi.submit(submissionId),
    onSuccess: (result) => {
      notify("Review submitted", {
        tone: "verified",
        detail: `${result.teacher_total.toFixed(1)} marks recorded across ${pluralize(result.answer_count, "answer")}.`,
      });
      void queryClient.invalidateQueries({ queryKey: ["reviews", "queue"] });
    },
    onError: (err) =>
      notify("Review not submitted", {
        tone: "review",
        detail: errorText(err),
      }),
  });

  const items = queueQuery.data ?? [];

  const exams = useMemo(() => {
    const map = new Map<string, string>();
    for (const item of items) map.set(item.exam_id, item.exam_title);
    return [...map.entries()]
      .map(([id, title]) => ({ id, title }))
      .sort((a, b) => a.title.localeCompare(b.title));
  }, [items]);

  const visibleItems = items.filter((item) => {
    if (examFilter && item.exam_id !== examFilter) return false;
    if (filter !== "all" && item.status !== filter) return false;
    return true;
  });

  const awaiting = items.filter((item) => item.reviewed_count < item.answer_count).length;

  return (
    <PageContainer>
      <PageHeader
        title="Evaluation Queue"
        description="Scripts assigned to you for a teacher decision. Only your own queue is shown."
        actions={
          <select
            className="field w-64"
            value={examFilter}
            onChange={(e) =>
              setSearchParams(e.target.value ? { exam: e.target.value } : {})
            }
            aria-label="Filter by examination"
          >
            <option value="">All examinations</option>
            {exams.map((exam) => (
              <option key={exam.id} value={exam.id}>
                {exam.title}
              </option>
            ))}
          </select>
        }
      />

      <div className="flex flex-wrap items-center justify-between gap-space-sm border-b border-outline-variant text-label-md">
        <div className="flex items-center gap-space-md">
          {FILTERS.map((entry) => (
            <button
              key={entry.key}
              type="button"
              onClick={() => setFilter(entry.key)}
              className={
                filter === entry.key
                  ? "border-b-2 border-primary pb-1 font-semibold text-primary"
                  : "pb-1 text-on-surface-variant transition-colors hover:text-on-surface"
              }
            >
              {entry.label}
            </button>
          ))}
        </div>
        <span className="pb-1 font-mono text-label-sm text-outline">
          {pluralize(visibleItems.length, "script")}
          {awaiting > 0 ? ` · ${pluralize(awaiting, "script")} awaiting decisions` : ""}
        </span>
      </div>

      {queueQuery.isLoading ? (
        <div className="flex flex-col gap-space-sm">
          {Array.from({ length: 4 }).map((_, i) => (
            <Skeleton key={i} className="h-24 w-full" />
          ))}
        </div>
      ) : queueQuery.isError ? (
        <EmptyState
          icon="error"
          title="Queue unavailable"
          description={errorText(queueQuery.error)}
        />
      ) : visibleItems.length === 0 ? (
        <EmptyState
          icon="task_alt"
          title={items.length === 0 ? "No scripts assigned" : "Nothing here yet"}
          description={
            items.length === 0
              ? "When an examination cell assigns you scripts from a batch, they will appear here for review."
              : "No scripts match this examination and state. Clear the filter to see your full queue."
          }
        />
      ) : (
        <div className="overflow-hidden rounded border border-outline-variant bg-surface-container-lowest">
          <ul className="divide-y divide-outline-variant">
            {visibleItems.map((item) => (
              <QueueRow
                key={`${item.submission_id}-${item.script_id ?? "legacy"}`}
                item={item}
                submitting={
                  submitMutation.isPending &&
                  submitMutation.variables === item.submission_id
                }
                onSubmit={() => submitMutation.mutate(item.submission_id)}
              />
            ))}
          </ul>
        </div>
      )}

      <p className=" text-body-sm text-on-surface-variant">
        <Icon name="info" className="mr-1 text-[14px] align-[-2px]" />
        Submit review becomes available once every answer has a decision; the server returns
        the exact count of answers still outstanding.
      </p>
    </PageContainer>
  );
}

function QueueRow({
  item,
  submitting,
  onSubmit,
}: {
  item: ReviewQueueItem;
  submitting: boolean;
  onSubmit: () => void;
}) {
  const total = item.answer_count;
  const reviewed = Math.min(item.reviewed_count, total);
  const percent = total > 0 ? (reviewed / total) * 100 : 0;
  const ready = total > 0 && reviewed >= total;

  return (
    <li className="flex flex-col gap-space-sm p-space-md transition-colors hover:bg-surface-container-low/40 lg:flex-row lg:items-center lg:justify-between">
      <div className="flex min-w-0 items-center gap-space-md">
        <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded border border-outline-variant bg-surface-container-low font-mono text-label-sm font-semibold text-primary">
          {reviewed}/{total}
        </span>
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-space-sm">
            <span className="truncate text-body-md font-medium text-on-surface">
              {item.student_name ?? "Unnamed candidate"}
            </span>
            <span className="rounded border border-outline-variant bg-surface-container-low px-1.5 py-0.5 font-mono text-label-sm text-on-surface-variant">
              {item.student_roll ?? "no roll"}
            </span>
            <StatusBadge tone={scriptTone(item.status)} label={scriptLabel(item.status)} dot />
            {item.flagged_count > 0 ? (
              <StatusBadge tone="review" label={pluralize(item.flagged_count, "flag")} />
            ) : null}
          </div>
          <div className="mt-0.5 flex flex-wrap items-center gap-space-sm text-label-sm text-on-surface-variant">
            <span className="truncate">{item.exam_title}</span>
            <span className="text-outline">·</span>
            <span className="font-mono">{pluralize(item.page_count, "page")}</span>
            <span className="text-outline">·</span>
            <span className="font-mono">
              {reviewed}/{total} answers reviewed
            </span>
          </div>
          <div className="mt-1.5 max-w-sm">
            <ProgressBar value={percent} tone={ready ? "verified" : "review"} height="h-1" />
          </div>
        </div>
      </div>

      <div className="flex shrink-0 flex-wrap items-center gap-space-sm">
        <button
          type="button"
          className="btn-secondary px-space-md py-1.5 text-label-md"
          onClick={onSubmit}
          disabled={submitting}
          title={
            ready
              ? "Submit this script's review"
              : `${total - reviewed} answer${total - reviewed === 1 ? "" : "s"} still need a decision`
          }
        >
          <Icon name="task_alt" className="text-[16px]" />
          {submitting ? "Submitting…" : "Submit review"}
        </button>
        <Link
          to={`/submissions/${item.submission_id}/evaluate`}
          className="btn-primary px-space-md py-1.5 text-label-md"
        >
          <Icon name="edit_note" className="text-[16px]" />
          Open review
        </Link>
      </div>
    </li>
  );
}
