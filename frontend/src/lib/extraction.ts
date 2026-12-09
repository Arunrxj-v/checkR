// Pure rules for the rubric-extraction review UI.

import type { ExtractionValidation, RubricExtractionStatus, UserRole } from "./types";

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
