import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { Link, useParams } from "react-router-dom";

import { useAuth } from "@/auth/AuthContext";
import { useCrumbs } from "@/components/layout/AppShell";
import { PageContainer, PageHeader } from "@/components/layout/PageHeader";
import { EmptyState } from "@/components/ui/EmptyState";
import { Icon } from "@/components/ui/Icon";
import { Modal } from "@/components/ui/Modal";
import { Skeleton, Spinner } from "@/components/ui/Spinner";
import { StatusBadge } from "@/components/ui/StatusBadge";
import { useToast } from "@/components/ui/Toaster";
import { examApi, publicationApi, resultApi } from "@/lib/api";
import { formatDateTime, formatPercent } from "@/lib/format";
import { canPublishResults } from "@/lib/navigation";
import {
  publicationLabel,
  publicationTone,
  submissionLabel,
  submissionTone,
} from "@/lib/status";
import type { ExamResultOverview, Publication } from "@/lib/types";

import { errorText } from "./ExamsPage";

function downloadCsv(filename: string, rows: ExamResultOverview["rows"]) {
  const header = ["Rank", "Candidate", "Roll", "Status", "AI Total", "Final Total", "Max", "Percentage", "Flagged"];
  const sorted = [...rows].sort((a, b) => (b.percentage ?? -1) - (a.percentage ?? -1));
  const lines = sorted.map((row, index) =>
    [
      index + 1,
      row.student_name ?? "",
      row.student_roll ?? "",
      row.status,
      row.ai_total_marks.toFixed(2),
      row.final_total_marks.toFixed(2),
      row.max_total_marks.toFixed(2),
      row.percentage === null ? "" : row.percentage.toFixed(2),
      row.flagged_count,
    ]
      .map((cell) => `"${String(cell).replace(/"/g, '""')}"`)
      .join(","),
  );
  const csv = [header.join(","), ...lines].join("\n");
  const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  link.click();
  URL.revokeObjectURL(url);
}

export function ExamResultsPage() {
  const { examId = "" } = useParams();
  const { notify } = useToast();
  const { user } = useAuth();
  const canPublish = canPublishResults(user?.role);

  const examQuery = useQuery({ queryKey: ["exam", examId], queryFn: () => examApi.get(examId), enabled: Boolean(examId) });

  const resultsQuery = useQuery({
    queryKey: ["exam-results", examId],
    queryFn: () => resultApi.forExam(examId),
    enabled: Boolean(examId),
  });

  useCrumbs(
    [
      { label: "Results", to: "/results" },
      { label: examQuery.data?.title ?? "Examination" },
    ],
    [examQuery.data?.title],
  );

  const overview = resultsQuery.data;
  const exam = examQuery.data;
  const ranked = overview ? [...overview.rows].sort((a, b) => (b.percentage ?? -1) - (a.percentage ?? -1)) : [];

  return (
    <PageContainer>
      <PageHeader
        title={exam ? `Results · ${exam.title}` : "Results"}
        description="Aggregated candidate performance for this examination."
        actions={
          <button
            type="button"
            className="btn-secondary h-8 px-space-md  text-label-md"
            disabled={!overview || ranked.length === 0}
            onClick={() => {
              if (!overview || !exam) return;
              downloadCsv(`${exam.subject_code ?? "exam"}-results.csv`, overview.rows);
              notify("Results exported", { tone: "verified", detail: "CSV downloaded." });
            }}
          >
            <Icon name="download" className="text-[16px]" /> Export CSV
          </button>
        }
      />

      {canPublish ? <PublicationPanel examId={examId} /> : null}

      {resultsQuery.isLoading ? (
        <>
          <Skeleton className="h-20 w-full" />
          <Skeleton className="h-64 w-full" />
        </>
      ) : resultsQuery.isError || !overview ? (
        <EmptyState icon="error" title="Results unavailable" description={errorText(resultsQuery.error)} />
      ) : (
        <>
          <div className="grid grid-cols-2 divide-y divide-outline-variant rounded border border-outline-variant bg-surface-container-lowest lg:grid-cols-4 lg:divide-x lg:divide-y-0">
            <Metric label="Scripts" value={String(overview.submission_count)} />
            <Metric label="Completed" value={String(overview.completed_count)} />
            <Metric label="Average" value={overview.average_percentage === null ? "—" : formatPercent(overview.average_percentage)} />
            <Metric
              label="Range"
              value={
                overview.highest_percentage === null
                  ? "—"
                  : `${formatPercent(overview.lowest_percentage ?? 0, 0)} – ${formatPercent(overview.highest_percentage, 0)}`
              }
            />
          </div>

          {ranked.length === 0 ? (
            <EmptyState
              icon="bar_chart"
              title="No results yet"
              description="Once candidate scripts are reviewed and finalised they will appear here."
            />
          ) : (
            <div className="overflow-hidden rounded border border-outline-variant bg-surface-container-lowest">
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left">
                  <thead>
                    <tr className="border-b border-outline-variant bg-surface-container-low/70  text-label-sm uppercase tracking-wider text-on-surface-variant">
                      <th className="w-14 px-space-md py-2.5 font-medium">Rank</th>
                      <th className="px-space-md py-2.5 font-medium">Candidate</th>
                      <th className="px-space-md py-2.5 font-medium">Roll</th>
                      <th className="px-space-md py-2.5 font-medium">Status</th>
                      <th className="px-space-md py-2.5 text-right font-medium">AI</th>
                      <th className="px-space-md py-2.5 text-right font-medium">Final</th>
                      <th className="px-space-md py-2.5 text-right font-medium">%</th>
                      <th className="px-space-md py-2.5 text-right font-medium">Flagged</th>
                      <th className="px-space-md py-2.5 text-right font-medium" />
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-outline-variant  text-body-sm">
                    {ranked.map((row, index) => (
                      <tr key={row.submission_id} className="transition-colors hover:bg-surface-container-low/40">
                        <td className="px-space-md py-2.5 font-mono tnum text-outline">{index + 1}</td>
                        <td className="px-space-md py-2.5 font-medium text-on-surface">{row.student_name ?? "Unnamed candidate"}</td>
                        <td className="px-space-md py-2.5 font-mono text-on-surface-variant">{row.student_roll ?? "—"}</td>
                        <td className="px-space-md py-2.5">
                          <StatusBadge tone={submissionTone(row.status)} label={submissionLabel(row.status)} dot />
                        </td>
                        <td className="px-space-md py-2.5 text-right font-mono tnum text-on-surface-variant">
                          {row.ai_total_marks.toFixed(1)}
                        </td>
                        <td className="px-space-md py-2.5 text-right font-mono tnum font-medium text-on-surface">
                          {row.final_total_marks.toFixed(1)}
                          <span className="text-outline"> / {row.max_total_marks.toFixed(0)}</span>
                        </td>
                        <td className="px-space-md py-2.5 text-right font-mono tnum text-secondary">
                          {formatPercent(row.percentage)}
                        </td>
                        <td className={`px-space-md py-2.5 text-right font-mono tnum ${row.flagged_count ? "text-review-fg" : "text-outline"}`}>
                          {row.flagged_count || "—"}
                        </td>
                        <td className="px-space-md py-2.5 text-right">
                          <Link to={`/submissions/${row.submission_id}`} className=" text-label-sm font-medium text-primary hover:underline">
                            Open
                          </Link>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </div>
          )}
        </>
      )}
    </PageContainer>
  );
}

function PublicationPanel({ examId }: { examId: string }) {
  const queryClient = useQueryClient();
  const { notify } = useToast();
  const [publishOpen, setPublishOpen] = useState(false);
  const [comment, setComment] = useState("");
  const [reopenOpen, setReopenOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [actionError, setActionError] = useState<string | null>(null);

  const publicationQuery = useQuery({
    queryKey: ["publication", examId],
    queryFn: ({ signal }) => publicationApi.get(examId, signal),
    enabled: Boolean(examId),
  });

  const publishMutation = useMutation({
    mutationFn: (text?: string) => publicationApi.publish(examId, text),
    onSuccess: (publication) => {
      setPublishOpen(false);
      setComment("");
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["publication", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exam", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exam-results", examId] });
      notify(`Results published${publication.version ? ` · version ${publication.version}` : ""}`, {
        tone: "verified",
        detail: "Students can now see their own published result.",
      });
    },
    onError: (err) => {
      const detail = errorText(err);
      setActionError(detail);
      notify("Could not publish results", { tone: "critical", detail });
    },
  });

  const reopenMutation = useMutation({
    mutationFn: (text: string) => publicationApi.reopen(examId, text),
    onSuccess: () => {
      setReopenOpen(false);
      setReason("");
      setActionError(null);
      void queryClient.invalidateQueries({ queryKey: ["publication", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exam", examId] });
      void queryClient.invalidateQueries({ queryKey: ["exam-results", examId] });
      notify("Publication reopened", {
        tone: "neutral",
        detail: "Students can no longer see the result until it is published again.",
      });
    },
    onError: (err) => {
      const detail = errorText(err);
      setActionError(detail);
      notify("Could not reopen publication", { tone: "critical", detail });
    },
  });

  const publication: Publication | undefined = publicationQuery.data;
  const readiness = publication?.readiness;
  const published = publication?.status === "published";

  return (
    <section className="flex flex-col rounded border border-outline-variant bg-surface-container-lowest">
      <div className="flex flex-wrap items-center justify-between gap-space-sm border-b border-outline-variant px-space-md py-space-sm">
        <div className="flex flex-wrap items-center gap-space-sm">
          <h2 className="text-label-md font-semibold uppercase tracking-wider text-primary">
            Publication
          </h2>
          {publication ? (
            <StatusBadge
              tone={publicationTone(publication.status)}
              label={publicationLabel(publication.status)}
              dot
            />
          ) : null}
          {publication?.version ? (
            <span className="rounded border border-outline-variant px-1.5 py-0.5 font-mono text-[10px] text-on-surface-variant">
              v{publication.version}
            </span>
          ) : null}
        </div>
        <div className="flex flex-wrap items-center gap-space-sm">
          {published ? (
            <button
              type="button"
              className="btn-secondary px-space-md py-1.5 text-label-md"
              onClick={() => {
                setReopenOpen(true);
                setReason("");
                setActionError(null);
              }}
            >
              <Icon name="lock_open" className="text-[16px]" /> Reopen publication
            </button>
          ) : (
            <button
              type="button"
              className="btn-primary px-space-md py-1.5 text-label-md"
              onClick={() => {
                setPublishOpen(true);
                setComment("");
                setActionError(null);
              }}
              disabled={!readiness?.ready || publishMutation.isPending}
              title={
                readiness?.ready
                  ? "Publish the reviewed results"
                  : readiness?.reasons.length
                    ? readiness.reasons.join(" ")
                    : "Readiness is still being checked"
              }
            >
              {publishMutation.isPending ? (
                <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />
              ) : (
                <Icon name="publish" className="text-[16px]" />
              )}
              Publish results
            </button>
          )}
        </div>
      </div>

      <div className="flex flex-col gap-space-md p-space-md">
        {publicationQuery.isLoading ? (
          <Skeleton className="h-20 w-full" />
        ) : publicationQuery.isError || !publication || !readiness ? (
          <p className="rounded border border-critical-border bg-critical-bg px-space-sm py-1.5 text-body-sm text-critical-fg">
            {errorText(publicationQuery.error)}
          </p>
        ) : (
          <>
            <div className="grid grid-cols-2 divide-y divide-outline-variant rounded border border-outline-variant lg:grid-cols-4 lg:divide-x lg:divide-y-0">
              <PublicationStat
                label="Review complete"
                value={`${readiness.review_complete}/${readiness.total_scripts}`}
              />
              <PublicationStat label="Unreviewed answers" value={String(readiness.unreviewed_answers)} />
              <PublicationStat label="Open exceptions" value={String(readiness.unresolved_exceptions)} />
              <PublicationStat
                label="Readiness"
                value={readiness.ready ? "Ready" : "Not ready"}
                tone={readiness.ready ? "verified" : "review"}
              />
            </div>

            {readiness.reasons.length > 0 ? (
              <div className="flex items-start gap-space-sm rounded border border-review-border bg-review-bg px-space-sm py-2 text-body-sm text-review-fg">
                <Icon name="warning" className="mt-0.5 text-[16px]" />
                <div>
                  <p className="font-medium">Publication is blocked until these are cleared:</p>
                  <ul className="mt-1 list-disc pl-4">
                    {readiness.reasons.map((reason) => (
                      <li key={reason}>{reason}</li>
                    ))}
                  </ul>
                </div>
              </div>
            ) : (
              <p className="flex items-center gap-1 text-body-sm text-verified-fg">
                <Icon name="verified" className="text-[16px]" />
                Every script is reviewed, every answer has a teacher decision and no exceptions remain.
              </p>
            )}

            {actionError ? (
              <div className="flex items-start gap-space-sm rounded border border-critical-border bg-critical-bg px-space-sm py-1.5 text-body-sm text-critical-fg">
                <Icon name="error" className="mt-0.5 text-[16px]" />
                <span>{actionError}</span>
              </div>
            ) : null}

            <div className="flex flex-wrap gap-space-lg font-mono text-label-sm text-outline">
              <span>Published {formatDateTime(publication.published_at)}</span>
              {publication.reopened_at ? (
                <span>Reopened {formatDateTime(publication.reopened_at)}</span>
              ) : null}
              {publication.reopen_reason ? (
                <span className="text-review-fg">Reason: {publication.reopen_reason}</span>
              ) : null}
            </div>
          </>
        )}
      </div>

      <Modal
        open={publishOpen}
        onClose={() => {
          setPublishOpen(false);
          setComment("");
        }}
        title="Publish results"
        description="This creates an immutable version from teacher scores and reveals each student's own result."
        footer={
          <>
            <button
              type="button"
              className="btn-secondary px-space-md py-1.5 text-label-md"
              onClick={() => {
                setPublishOpen(false);
                setComment("");
              }}
            >
              Cancel
            </button>
            <button
              type="button"
              className="btn-primary px-space-md py-1.5 text-label-md"
              onClick={() => publishMutation.mutate(comment.trim() || undefined)}
              disabled={publishMutation.isPending}
            >
              {publishMutation.isPending ? (
                <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />
              ) : (
                <Icon name="publish" className="text-[16px]" />
              )}
              Publish
            </button>
          </>
        }
      >
        <label className="flex flex-col gap-1 text-label-md text-on-surface-variant">
          Comment (optional)
          <textarea
            className="field"
            rows={3}
            value={comment}
            onChange={(event) => setComment(event.target.value)}
            placeholder="Note for the audit trail"
          />
        </label>
      </Modal>

      <Modal
        open={reopenOpen}
        onClose={() => {
          setReopenOpen(false);
          setReason("");
        }}
        title="Reopen publication"
        description="A reason is required. The published result is withdrawn from students until a new version is published."
        footer={
          <>
            <button
              type="button"
              className="btn-secondary px-space-md py-1.5 text-label-md"
              onClick={() => {
                setReopenOpen(false);
                setReason("");
              }}
            >
              Cancel
            </button>
            <button
              type="button"
              className="btn-destructive px-space-md py-1.5 text-label-md"
              onClick={() => reopenMutation.mutate(reason.trim())}
              disabled={reopenMutation.isPending || reason.trim().length < 3}
            >
              {reopenMutation.isPending ? (
                <Spinner className="h-3.5 w-3.5 border-white/40 border-t-white" />
              ) : null}
              Reopen publication
            </button>
          </>
        }
      >
        <label className="flex flex-col gap-1 text-label-md text-on-surface-variant">
          Reason for reopening
          <textarea
            className="field"
            rows={4}
            value={reason}
            onChange={(event) => setReason(event.target.value)}
            placeholder="e.g. A marking error was found in question 4."
          />
        </label>
        <p className="mt-1 text-label-sm text-outline">
          At least 3 characters. Recorded in the audit trail.
        </p>
      </Modal>
    </section>
  );
}

function PublicationStat({
  label,
  value,
  tone,
}: {
  label: string;
  value: string;
  tone?: "verified" | "review";
}) {
  return (
    <div className="flex flex-col p-space-md">
      <span className="text-label-sm uppercase tracking-wider text-outline">{label}</span>
      <span
        className={`mt-1 font-mono text-headline-sm font-semibold tnum ${
          tone === "review"
            ? "text-review-fg"
            : tone === "verified"
              ? "text-verified-fg"
              : "text-primary"
        }`}
      >
        {value}
      </span>
    </div>
  );
}

function Metric({ label, value }: { label: string; value: string }) {
  return (
    <div className="flex flex-col p-space-md">
      <span className=" text-label-sm uppercase tracking-wider text-outline">{label}</span>
      <span className="mt-1 font-mono text-headline-lg font-semibold tnum text-primary">{value}</span>
    </div>
  );
}
