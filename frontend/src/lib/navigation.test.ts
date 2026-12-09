import { describe, expect, it } from "vitest";

import {
  canAccessPath,
  canManageBatches,
  canPublishResults,
  canReview,
  canSeeMarks,
  homePathForRole,
  isReadOnly,
  navigationForRole,
} from "./navigation";
import type { UserRole } from "./types";

const labels = (role: UserRole) => navigationForRole(role).map((item) => item.label);

describe("role navigation visibility", () => {
  it("gives students only My Results", () => {
    expect(labels("student")).toEqual(["My Results"]);
    expect(canAccessPath("student", "/my-results")).toBe(true);
    expect(canAccessPath("student", "/exams")).toBe(false);
    expect(canAccessPath("student", "/evaluation")).toBe(false);
    expect(canAccessPath("student", "/results")).toBe(false);
    expect(homePathForRole("student")).toBe("/my-results");
  });

  it("gives uploaders the intake dashboard and batches, never marks surfaces", () => {
    expect(labels("uploader")).toEqual(["Dashboard", "Batches"]);
    expect(canAccessPath("uploader", "/dashboard")).toBe(true);
    expect(canAccessPath("uploader", "/exams")).toBe(false);
    expect(canAccessPath("uploader", "/batches")).toBe(true);
    expect(canAccessPath("uploader", "/results")).toBe(false);
    expect(canAccessPath("uploader", "/evaluation")).toBe(false);
    expect(canSeeMarks("uploader")).toBe(false);
    expect(canReview("uploader")).toBe(false);
    expect(canManageBatches("uploader")).toBe(true);
  });

  it("gives teachers the dashboard and evaluation desk only", () => {
    expect(labels("teacher")).toEqual(["Dashboard", "Evaluation"]);
    expect(canAccessPath("teacher", "/dashboard")).toBe(true);
    expect(canAccessPath("teacher", "/evaluation")).toBe(true);
    expect(canAccessPath("teacher", "/submissions/abc/evaluate")).toBe(true);
    expect(canAccessPath("teacher", "/results")).toBe(false);
    expect(canAccessPath("teacher", "/batches")).toBe(false);
    expect(canReview("teacher")).toBe(true);
    expect(canPublishResults("teacher")).toBe(false);
  });

  it("gives the exam cell dashboard, examinations, answer sheets, batches and results", () => {
    expect(labels("exam_cell")).toEqual([
      "Dashboard",
      "Examinations",
      "Answer Sheets",
      "Batches",
      "Results",
      "Settings",
    ]);
    expect(canAccessPath("exam_cell", "/dashboard")).toBe(true);
    expect(canAccessPath("exam_cell", "/results/exam-1")).toBe(true);
    expect(canAccessPath("exam_cell", "/evaluation")).toBe(false);
    expect(canAccessPath("exam_cell", "/submissions/abc")).toBe(true);
    expect(canAccessPath("exam_cell", "/submissions/abc/evaluate")).toBe(false);
    expect(canPublishResults("exam_cell")).toBe(true);
    expect(canReview("exam_cell")).toBe(false);
  });

  it("gives chiefs publication and review, auditors read-only intake", () => {
    expect(labels("chief_examiner")).toEqual([
      "Dashboard",
      "Examinations",
      "Evaluation",
      "Batches",
      "Results",
    ]);
    expect(canPublishResults("chief_examiner")).toBe(true);
    expect(canReview("chief_examiner")).toBe(true);

    expect(labels("auditor")).toEqual(["Settings"]);
    expect(isReadOnly("auditor")).toBe(true);
    expect(canManageBatches("auditor")).toBe(false);
    expect(canSeeMarks("auditor")).toBe(false);
    expect(canAccessPath("auditor", "/results")).toBe(false);
    expect(canAccessPath("auditor", "/exams")).toBe(false);
    expect(canAccessPath("auditor", "/settings")).toBe(true);
  });

  it("keeps platform and institution administrators minimal", () => {
    expect(labels("platform_operator")).toEqual(["Settings"]);
    expect(labels("institution_admin")).toEqual(["Settings"]);
    expect(canAccessPath("platform_operator", "/exams")).toBe(false);
    expect(canAccessPath("institution_admin", "/settings")).toBe(true);
    expect(homePathForRole("institution_admin")).toBe("/settings");
    expect(homePathForRole("exam_cell")).toBe("/dashboard");
    expect(homePathForRole("teacher")).toBe("/dashboard");
  });

  it("maps legacy roles onto useful desks", () => {
    expect(labels("evaluator")).toEqual(["Dashboard", "Evaluation"]);
    expect(labels("admin")).toEqual([
      "Dashboard",
      "Examinations",
      "Answer Sheets",
      "Batches",
      "Evaluation",
      "Results",
      "Settings",
    ]);
    expect(canSeeMarks("admin")).toBe(true);
    expect(canAccessPath("admin", "/answer-sheets")).toBe(true);
  });

  it("keeps account settings reachable for every role", () => {
    for (const role of Object.keys({
      platform_operator: 1,
      institution_admin: 1,
      exam_cell: 1,
      uploader: 1,
      teacher: 1,
      chief_examiner: 1,
      auditor: 1,
      student: 1,
      admin: 1,
      evaluator: 1,
    }) as UserRole[]) {
      expect(canAccessPath(role, "/settings")).toBe(true);
    }
  });
});
