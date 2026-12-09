// Role-aware navigation and route visibility.
//
// This module is intentionally pure: the server remains the authority for
// access control, while these helpers decide which doors the desk shows a
// signed-in person. Keeping it free of React makes the visibility rules
// testable.

import type { UserRole } from "./types";

export interface RoleNavItem {
  to: string;
  label: string;
  icon: string;
  end?: boolean;
}

const DASHBOARD: RoleNavItem = { to: "/dashboard", label: "Dashboard", icon: "dashboard" };
const EXAMS: RoleNavItem = { to: "/exams", label: "Examinations", icon: "menu_book" };
const BATCHES: RoleNavItem = { to: "/batches", label: "Batches", icon: "inventory_2" };
const EVALUATION: RoleNavItem = { to: "/evaluation", label: "Evaluation", icon: "check_box" };
const RESULTS: RoleNavItem = { to: "/results", label: "Results", icon: "bar_chart" };
const ANSWER_SHEETS: RoleNavItem = {
  to: "/answer-sheets",
  label: "Answer Sheets",
  icon: "description",
};
const MY_RESULTS: RoleNavItem = { to: "/my-results", label: "My Results", icon: "school" };
const SETTINGS: RoleNavItem = { to: "/settings", label: "Settings", icon: "settings" };

const NAV_BY_ROLE: Record<UserRole, RoleNavItem[]> = {
  platform_operator: [SETTINGS],
  institution_admin: [SETTINGS],
  exam_cell: [DASHBOARD, EXAMS, ANSWER_SHEETS, BATCHES, RESULTS, SETTINGS],
  uploader: [DASHBOARD, BATCHES],
  teacher: [DASHBOARD, EVALUATION],
  chief_examiner: [DASHBOARD, EXAMS, EVALUATION, BATCHES, RESULTS],
  auditor: [SETTINGS],
  student: [MY_RESULTS],
  admin: [DASHBOARD, EXAMS, ANSWER_SHEETS, BATCHES, EVALUATION, RESULTS, SETTINGS],
  evaluator: [DASHBOARD, EVALUATION],
};

/** Main navigation items for a role, in desk order. */
export function navigationForRole(role: UserRole | null | undefined): RoleNavItem[] {
  if (!role) return [];
  return NAV_BY_ROLE[role] ?? [];
}

const ACCESS_PREFIXES: Record<UserRole, string[]> = {
  platform_operator: [],
  institution_admin: [],
  exam_cell: ["/dashboard", "/exams", "/answer-sheets", "/batches", "/results", "/submissions"],
  uploader: ["/dashboard", "/batches"],
  teacher: ["/dashboard", "/evaluation", "/submissions"],
  chief_examiner: ["/dashboard", "/exams", "/batches", "/evaluation", "/results", "/submissions"],
  auditor: [],
  student: ["/my-results"],
  admin: [
    "/dashboard",
    "/exams",
    "/answer-sheets",
    "/batches",
    "/evaluation",
    "/results",
    "/submissions",
  ],
  evaluator: ["/dashboard", "/evaluation", "/submissions"],
};

/** Where a role lands when it opens the desk. */
export function homePathForRole(role: UserRole | null | undefined): string {
  switch (role) {
    case "student":
      return "/my-results";
    case "uploader":
    case "exam_cell":
    case "admin":
    case "teacher":
    case "evaluator":
    case "chief_examiner":
      return "/dashboard";
    case "auditor":
      return "/settings";
    case "platform_operator":
    case "institution_admin":
    default:
      return "/settings";
  }
}

/** Whether the role can open a business route. Account settings stay open to all. */
export function canAccessPath(role: UserRole | null | undefined, pathname: string): boolean {
  if (!role) return false;
  if (pathname === "/" || pathname === "/settings") return true;
  // The review workspace is stricter than general submission inspection: an
  // exam cell can read a submission record but may not perform teacher review.
  if (/^\/submissions\/[^/]+\/evaluate(?:\/|$)/.test(pathname) && !canReview(role)) {
    return false;
  }
  return (ACCESS_PREFIXES[role] ?? []).some(
    (prefix) => pathname === prefix || pathname.startsWith(`${prefix}/`),
  );
}

/** Roles that may read candidate marks and answer-level scores. */
export function canSeeMarks(role: UserRole | null | undefined): boolean {
  return (
    role === "exam_cell" ||
    role === "teacher" ||
    role === "chief_examiner" ||
    role === "evaluator" ||
    role === "admin"
  );
}

/** Roles that may review, flag and submit scripts. */
export function canReview(role: UserRole | null | undefined): boolean {
  return role === "teacher" || role === "chief_examiner" || role === "evaluator" || role === "admin";
}

/** Roles that may define questions, lock rubrics and upload official papers. */
export function canManageExams(role: UserRole | null | undefined): boolean {
  return role === "exam_cell" || role === "admin";
}

export function canLockRubric(role: UserRole | null | undefined): boolean {
  return canManageExams(role);
}

export function canUploadPapers(role: UserRole | null | undefined): boolean {
  return canManageExams(role);
}

/** Roles that may create, upload to and submit an intake batch. */
export function canManageBatches(role: UserRole | null | undefined): boolean {
  return role === "uploader" || role === "exam_cell" || role === "admin";
}

/** Read-only batch access (auditors inspect intake without changing it). */
export function canViewBatches(role: UserRole | null | undefined): boolean {
  return canManageBatches(role) || role === "chief_examiner";
}

export function canPublishResults(role: UserRole | null | undefined): boolean {
  return role === "exam_cell" || role === "chief_examiner" || role === "admin";
}

/** Roles whose desk never offers mutating actions. */
export function isReadOnly(role: UserRole | null | undefined): boolean {
  return (
    role === "auditor" ||
    role === "platform_operator" ||
    role === "institution_admin"
  );
}
