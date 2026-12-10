// Pure rules for the rubric-extraction review UI.

import { ApiError } from "./api";
import type { Tone } from "./status";
import type {
  BatchReplacementInfo,
  ExtractionValidation,
  RubricExtraction,
  RubricExtractionStatus,
  RubricReplacementPreflight,
  SourceMatch,
  UserRole,
} from "./types";

export function canExtractRubric(input: {
  role: UserRole | null | undefined;
  hasQuestionPaper: boolean;
  rubricLocked: boolean;
  aiAvailable: boolean | null;
}): { enabled: boolean; reason: string | null } {
  if (input.role !== "exam_cell" && input.role !== "admin") {
    return { enabled: false, reason: "Only the examination cell can extract rubrics." };
  }
  if (input.rubricLocked) {
    return { enabled: false, reason: "The rubric is locked. Create a new version first." };
  }
  if (!input.hasQuestionPaper) {
    return { enabled: false, reason: "Upload the official question paper first." };
  }
  if (input.aiAvailable === false) {
    return { enabled: false, reason: "The configured AI provider is unavailable." };
  }
  return { enabled: true, reason: null };
}

export function extractionStatusLabel(status: RubricExtractionStatus): string {
  switch (status) {
    case "queued":
      return "Queued";
    case "extracting":
      return "Extracting text / OCR";
    case "parsing":
      return "Parsing official papers";
    case "validating":
      return "Validating draft";
    case "draft_ready":
      return "Draft ready for review";
    case "failed":
      return "Extraction failed";
    case "applied":
      return "Applied";
    case "discarded":
      return "Discarded";
    default:
      return status;
  }
}

export function extractionIsActive(status: RubricExtractionStatus): boolean {
  return status === "queued" || status === "extracting" || status === "parsing" || status === "validating";
}

export function extractionProvenance(
  extraction: Pick<
    RubricExtraction,
    "provider" | "model" | "prompt_version" | "extraction_mode"
  >,
): string {
  const model = extraction.model || "unknown model";
  const prompt = extraction.prompt_version || "unknown prompt";
  const mode = extraction.extraction_mode === "two_pass" ? " · two-pass" : "";
  return `Draft by ${model} · ${prompt}${mode}`;
}

export function sourceMatchMeta(
  match: SourceMatch | null | undefined,
  score?: number | null,
): { label: string; tone: Tone; detail: string } {
  switch (match) {
    case "exact":
      return {
        label: "exact",
        tone: "verified",
        detail: "Excerpt matched the cited page exactly.",
      };
    case "normalized":
      return {
        label: "normalized",
        tone: "info",
        detail: "Matched after whitespace, line-wrap or typography normalization.",
      };
    case "fuzzy":
      return {
        label: score != null ? `fuzzy ${Math.round(score * 100)}%` : "fuzzy",
        tone: "info",
        detail: "Matched fuzzily above the 92% acceptance threshold.",
      };
    case "missing":
      return {
        label: "missing",
        tone: "critical",
        detail: "Excerpt was not found on the cited page. Review it before applying.",
      };
    default:
      return {
        label: "unverified",
        tone: "neutral",
        detail: "Source match has not been computed.",
      };
  }
}

export function canApplyExtraction(input: {
  validation: ExtractionValidation | null;
  acceptWarnings: boolean;
  hasExistingQuestions: boolean;
  replaceConfirmed: boolean;
}): { enabled: boolean; reason: string | null } {
  if (!input.validation) {
    return { enabled: false, reason: "The draft has not been validated." };
  }
  if (!input.validation.valid) {
    return { enabled: false, reason: "Resolve the validation errors before applying." };
  }
  if (input.validation.requires_override && !input.acceptWarnings) {
    return { enabled: false, reason: "Review and accept the warnings first." };
  }
  if (input.hasExistingQuestions && !input.replaceConfirmed) {
    return { enabled: false, reason: "Confirm that the existing draft should be replaced." };
  }
  return { enabled: true, reason: null };
}


export interface ReplacementError {
  code: string;
  message: string;
  scripts_total?: number;
  scripts_with_evaluations?: number;
  scripts_with_teacher_reviews?: number;
  active_batches?: number;
  actions?: string[];
}

const REPLACEMENT_CODES = new Set([
  "rubric_replacement_has_scripts",
  "rubric_replacement_has_evaluations",
  "rubric_replacement_active_batch",
  "rubric_replacement_rubric_locked",
]);

export function replacementErrorFrom(error: unknown): ReplacementError | null {
  if (!(error instanceof ApiError)) return null;
  const detail = error.detail;
  if (!detail || typeof detail !== "object" || !("code" in detail)) return null;
  const code = String((detail as { code: unknown }).code);
  if (!REPLACEMENT_CODES.has(code)) return null;
  return detail as ReplacementError;
}


export function preflightBlocksApply(
  preflight: RubricReplacementPreflight | null | undefined,
): boolean {
  return Boolean(preflight && !preflight.can_replace);
}

export function deletableTestBatches(
  preflight: RubricReplacementPreflight | null | undefined,
): BatchReplacementInfo[] {
  return preflight?.batches.filter((batch) => batch.can_delete) ?? [];
}

export function canDeleteTestBatch(
  preflight: RubricReplacementPreflight | null | undefined,
): boolean {
  return Boolean(
    preflight?.blockers.some((blocker) =>
      blocker.actions.includes("delete_test_batch"),
    ),
  );
}

export function deleteConfirmationValid(
  confirmation: string,
  batchId: string | null | undefined,
): boolean {
  const value = confirmation.trim();
  return Boolean(batchId) && (value === "DELETE" || value === batchId);
}
