import { describe, expect, it } from "vitest";

import {
  canApplyExtraction,
  canExtractRubric,
  extractionIsActive,
  extractionStatusLabel,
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
