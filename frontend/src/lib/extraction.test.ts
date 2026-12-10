import { describe, expect, it } from "vitest";

import { ApiError } from "./api";
import {
  canApplyExtraction,
  canDeleteTestBatch,
  canExtractRubric,
  deleteConfirmationValid,
  deletableTestBatches,
  extractionIsActive,
  extractionProvenance,
  extractionStatusLabel,
  preflightBlocksApply,
  replacementErrorFrom,
  sourceMatchMeta,
} from "./extraction";
import type { ExtractionValidation } from "./types";

const valid: ExtractionValidation = {
  valid: true,
  requires_override: false,
  question_count: 3,
  computed_total_marks: 12,
  warnings: [],
};

const warned: ExtractionValidation = { ...valid, requires_override: true, warnings: ["Choice rules"] };

describe("rubric extraction visibility", () => {
  it("only allows exam cell/admin with a paper and available AI", () => {
    expect(
      canExtractRubric({
        role: "exam_cell",
        hasQuestionPaper: true,
        rubricLocked: false,
        aiAvailable: true,
      }).enabled,
    ).toBe(true);
    expect(
      canExtractRubric({
        role: "teacher",
        hasQuestionPaper: true,
        rubricLocked: false,
        aiAvailable: true,
      }).enabled,
    ).toBe(false);
    expect(
      canExtractRubric({
        role: "uploader",
        hasQuestionPaper: true,
        rubricLocked: false,
        aiAvailable: true,
      }).enabled,
    ).toBe(false);
    expect(
      canExtractRubric({
        role: "student",
        hasQuestionPaper: true,
        rubricLocked: false,
        aiAvailable: true,
      }).enabled,
    ).toBe(false);
  });

  it("explains why extraction is disabled", () => {
    expect(
      canExtractRubric({
        role: "exam_cell",
        hasQuestionPaper: false,
        rubricLocked: false,
        aiAvailable: true,
      }).reason,
    ).toMatch(/question paper/i);
    expect(
      canExtractRubric({
        role: "exam_cell",
        hasQuestionPaper: true,
        rubricLocked: true,
        aiAvailable: true,
      }).reason,
    ).toMatch(/locked/i);
    expect(
      canExtractRubric({
        role: "exam_cell",
        hasQuestionPaper: true,
        rubricLocked: false,
        aiAvailable: false,
      }).reason,
    ).toMatch(/unavailable/i);
  });

  it("reports progress states", () => {
    expect(extractionStatusLabel("extracting")).toBe("Extracting text / OCR");
    expect(extractionStatusLabel("draft_ready")).toBe("Draft ready for review");
    expect(extractionIsActive("queued")).toBe(true);
    expect(extractionIsActive("draft_ready")).toBe(false);
    expect(extractionIsActive("failed")).toBe(false);
  });
});

describe("apply gating", () => {
  it("requires a valid draft", () => {
    expect(
      canApplyExtraction({
        validation: null,
        acceptWarnings: false,
        hasExistingQuestions: false,
        replaceConfirmed: false,
      }).enabled,
    ).toBe(false);
    expect(
      canApplyExtraction({
        validation: { ...valid, valid: false },
        acceptWarnings: true,
        hasExistingQuestions: false,
        replaceConfirmed: false,
      }).enabled,
    ).toBe(false);
  });

  it("requires explicit warning acceptance and replace confirmation", () => {
    expect(
      canApplyExtraction({
        validation: warned,
        acceptWarnings: false,
        hasExistingQuestions: false,
        replaceConfirmed: false,
      }).enabled,
    ).toBe(false);
    expect(
      canApplyExtraction({
        validation: warned,
        acceptWarnings: true,
        hasExistingQuestions: false,
        replaceConfirmed: false,
      }).enabled,
    ).toBe(true);
    expect(
      canApplyExtraction({
        validation: valid,
        acceptWarnings: false,
        hasExistingQuestions: true,
        replaceConfirmed: false,
      }).enabled,
    ).toBe(false);
    expect(
      canApplyExtraction({
        validation: valid,
        acceptWarnings: false,
        hasExistingQuestions: true,
        replaceConfirmed: true,
      }).enabled,
    ).toBe(true);
  });
});

describe("extraction provenance and source badges", () => {
  it("shows the dedicated model and prompt version", () => {
    expect(
      extractionProvenance({
        provider: "ollama",
        model: "qwen3:8b",
        prompt_version: "rubric_extraction_v2",
        extraction_mode: "single_pass",
      }),
    ).toBe("Draft by qwen3:8b · rubric_extraction_v2");
    expect(
      extractionProvenance({
        provider: "ollama",
        model: "qwen3:8b",
        prompt_version: "rubric_extraction_v2",
        extraction_mode: "two_pass",
      }),
    ).toBe("Draft by qwen3:8b · rubric_extraction_v2 · two-pass");
  });

  it("renders source match states with the right tone", () => {
    expect(sourceMatchMeta("exact").tone).toBe("verified");
    expect(sourceMatchMeta("normalized").tone).toBe("info");
    expect(sourceMatchMeta("fuzzy", 0.94).label).toBe("fuzzy 94%");
    expect(sourceMatchMeta("fuzzy", 0.94).tone).toBe("info");
    expect(sourceMatchMeta("missing").tone).toBe("critical");
    expect(sourceMatchMeta(undefined).tone).toBe("neutral");
  });
});


describe("structured replacement errors", () => {
  it("recognises the script/evaluation 409 codes", () => {
    const scriptError = new ApiError(409, "This exam has 1 script attached.", {
      code: "rubric_replacement_has_scripts",
      message: "This exam has 1 script attached.",
      scripts_total: 1,
      actions: ["apply_to_new_exam"],
    });
    expect(replacementErrorFrom(scriptError)?.scripts_total).toBe(1);
    expect(replacementErrorFrom(scriptError)?.actions).toContain("apply_to_new_exam");

    const evalError = new ApiError(409, "Evaluations exist.", {
      code: "rubric_replacement_has_evaluations",
      message: "Evaluations exist.",
      scripts_with_evaluations: 1,
    });
    expect(replacementErrorFrom(evalError)?.scripts_with_evaluations).toBe(1);
  });

  it("does not treat a generic error as a replacement blocker", () => {
    expect(replacementErrorFrom(new ApiError(409, "Confirm replace draft."))).toBeNull();
    expect(replacementErrorFrom(new Error("boom"))).toBeNull();
  });
});


describe("replacement preflight UI rules", () => {
  const preflight = {
    can_replace: false,
    scripts_total: 1,
    scripts_with_evaluations: 0,
    scripts_with_teacher_reviews: 0,
    active_batches: 1,
    blockers: [
      {
        code: "scripts_attached",
        message: "This exam has 1 script attached.",
        actions: ["delete_test_batch", "apply_to_new_exam"],
      },
    ],
    batches: [
      {
        id: "batch-1",
        name: "Test batch",
        status: "draft",
        scripts_total: 1,
        scripts_with_evaluations: 0,
        scripts_with_teacher_reviews: 0,
        active: true,
        can_delete: true,
      },
      {
        id: "batch-2",
        name: "Evaluated batch",
        status: "evaluation_complete",
        scripts_total: 1,
        scripts_with_evaluations: 1,
        scripts_with_teacher_reviews: 0,
        active: false,
        can_delete: false,
      },
    ],
  };

  it("disables apply when the preflight says replacement is blocked", () => {
    expect(preflightBlocksApply(preflight)).toBe(true);
    expect(preflightBlocksApply({ ...preflight, can_replace: true })).toBe(false);
    expect(preflightBlocksApply(null)).toBe(false);
  });

  it("offers only deletable test batches", () => {
    expect(deletableTestBatches(preflight).map((batch) => batch.id)).toEqual([
      "batch-1",
    ]);
    expect(canDeleteTestBatch(preflight)).toBe(true);
    expect(
      canDeleteTestBatch({
        ...preflight,
        blockers: [
          {
            code: "scripts_have_evaluations",
            message: "Evaluations exist.",
            actions: ["apply_to_new_exam"],
          },
        ],
      }),
    ).toBe(false);
  });

  it("requires DELETE or the exact batch id", () => {
    expect(deleteConfirmationValid("DELETE", "batch-1")).toBe(true);
    expect(deleteConfirmationValid("batch-1", "batch-1")).toBe(true);
    expect(deleteConfirmationValid("delete", "batch-1")).toBe(false);
    expect(deleteConfirmationValid("batch-2", "batch-1")).toBe(false);
  });
});
