// @vitest-environment jsdom

import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { BatchesPage } from "./BatchesPage";
import { ApiError } from "@/lib/api";
import type { Batch, BatchDetail, BatchProgress, Exam } from "@/lib/types";

const api = vi.hoisted(() => ({
  examList: vi.fn(),
  batchList: vi.fn(),
  batchGet: vi.fn(),
  batchProgress: vi.fn(),
  create: vi.fn(),
  uploadScripts: vi.fn(),
  submit: vi.fn(),
  updateScript: vi.fn(),
  deleteScript: vi.fn(),
  retryScript: vi.fn(),
  resolveException: vi.fn(),
}));

vi.mock("@/auth/AuthContext", () => ({
  useAuth: () => ({ user: { id: "user-1", role: "exam_cell" } }),
}));

vi.mock("@/components/layout/AppShell", () => ({
  useCrumbs: () => undefined,
}));

vi.mock("@/components/ui/Toaster", () => ({
  useToast: () => ({ notify: vi.fn() }),
}));

vi.mock("@/lib/navigation", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/navigation")>();
  return { ...actual, canManageBatches: () => true };
});

vi.mock("@/lib/api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("@/lib/api")>();
  return {
    ...actual,
    examApi: { list: api.examList },
    batchApi: {
      create: api.create,
      list: api.batchList,
      get: api.batchGet,
      progress: api.batchProgress,
      uploadScripts: api.uploadScripts,
      submit: api.submit,
      updateScript: api.updateScript,
      deleteScript: api.deleteScript,
      retryScript: api.retryScript,
      resolveException: api.resolveException,
    },
  };
});

const exam = {
  id: "exam-1",
  title: "Computer Networks — Test",
  rubric_status: "locked",
  rubric_version: 1,
  locked_at: "2026-12-10T00:00:00Z",
  question_count: 2,
} as unknown as Exam;

const batch: Batch = {
  id: "batch-1",
  exam_id: "exam-1",
  name: "Draft intake",
  status: "draft",
  total_scripts: 0,
  ready_scripts: 0,
  exception_scripts: 0,
  submitted_at: null,
  completed_at: null,
  created_at: "2026-12-10T00:00:00Z",
};

const progress: BatchProgress = {
  batch_id: "batch-1",
  status: "draft",
  total_scripts: 0,
  by_status: {},
  open_exceptions: 0,
  updated_at: "2026-12-10T00:00:00Z",
};

function detail(
  scripts: BatchDetail["scripts"] = [],
  overrides: Partial<BatchDetail> = {},
): BatchDetail {
  return {
    ...batch,
    ...overrides,
    total_scripts: scripts.length,
    scripts,
    exceptions: [],
  };
}

function renderPage(
  scripts: BatchDetail["scripts"] = [],
  overrides: Partial<BatchDetail> = {},
) {
  const batchDetail = detail(scripts, overrides);
  api.examList.mockResolvedValue({ items: [exam], total: 1, limit: 200, offset: 0 });
  api.batchList.mockResolvedValue([batchDetail]);
  api.batchGet.mockResolvedValue(batchDetail);
  api.batchProgress.mockResolvedValue(progress);
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={["/batches?exam=exam-1&batch=batch-1"]}>
        <BatchesPage />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

async function fileInput() {
  return screen.findByLabelText(/choose files/i);
}

afterEach(cleanup);

describe("BatchesPage file staging", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("stages a snapshot of the selected FileList immediately", async () => {
    renderPage();
    const input = (await fileInput()) as HTMLInputElement;
    expect(input.disabled).toBe(false);
    const pdf = new File(["%PDF-1.4"], "alice.pdf", { type: "application/pdf" });
    const png = new File(["png"], "bob.png", { type: "image/png" });

    fireEvent.change(input, { target: { files: [pdf, png] } });

    expect(await screen.findByText("2 files staged")).toBeTruthy();
    const upload = screen.getByRole("button", { name: /^upload/i }) as HTMLButtonElement;
    expect(upload.disabled).toBe(false);
    expect(
      (screen.getByRole("button", { name: /submit batch/i }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
    expect(
      screen.getByText(/upload the staged files before submitting the batch/i),
    ).toBeTruthy();
  });

  it("rejects a file that is already staged and keeps the count stable", async () => {
    renderPage();
    const input = (await fileInput()) as HTMLInputElement;
    expect(input.disabled).toBe(false);
    const pdf = new File(["%PDF-1.4"], "alice.pdf", { type: "application/pdf" });
    const png = new File(["png"], "bob.png", { type: "image/png" });

    fireEvent.change(input, { target: { files: [pdf, png] } });
    expect(await screen.findByText("2 files staged")).toBeTruthy();

    fireEvent.change(input, { target: { files: [pdf] } });

    expect(
      await screen.findByText(/alice.pdf is already staged/i),
    ).toBeTruthy();
    expect(screen.getByText("2 files staged")).toBeTruthy();
  });

  it("keeps Upload disabled when no files are staged", async () => {
    renderPage();
    expect(await screen.findByText("0 files staged")).toBeTruthy();
    expect(
      (screen.getByRole("button", { name: /^upload/i }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
  });

  it("shows Needs attention instead of Ready for review when scripts are not ready", async () => {
    renderPage([], {
      status: "ready_for_review",
      display_status: "needs_attention",
      needs_attention: true,
      ready_scripts: 0,
      open_exceptions: 1,
    });

    expect((await screen.findAllByText("Needs attention")).length).toBeGreaterThan(0);
    expect(screen.queryByText("Ready for review")).toBeNull();
  });

  it("shows a structured 422 reason returned by the submit endpoint", async () => {
    renderPage([
      {
        id: "script-1",
        submission_id: "submission-1",
        student_name: "Mapped Candidate",
        student_roll: "R1",
        page_count: 2,
        missing_pages: [],
        sort_order: 0,
        status: "draft",
        assigned_teacher_id: null,
        error_message: null,
        original_filename: "mapped.pdf",
      },
    ]);
    const submit = (await screen.findByRole("button", {
      name: /submit batch/i,
    })) as HTMLButtonElement;
    expect(submit.disabled).toBe(false);
    api.submit.mockRejectedValueOnce(
      new ApiError(422, "Map every script with a roll number and page count.", {
        code: "batch_has_unmapped_scripts",
        message: "Map every script with a roll number and page count.",
        reasons: ["mapped.pdf: missing roll number."],
      }),
    );

    fireEvent.click(submit);

    expect(
      await screen.findByText(/map every script with a roll number/i),
    ).toBeTruthy();
  });

  it("disables Submit batch and explains an unmapped script", async () => {
    renderPage([
      {
        id: "script-1",
        submission_id: "submission-1",
        student_name: "Unmapped Candidate",
        student_roll: null,
        page_count: 1,
        missing_pages: [],
        sort_order: 0,
        status: "draft",
        assigned_teacher_id: null,
        error_message: null,
        original_filename: "unmapped.pdf",
      },
    ]);

    expect(
      await screen.findByText(/1 script\(s\) still need a roll number and page count/i),
    ).toBeTruthy();
    expect(
      (screen.getByRole("button", { name: /submit batch/i }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
  });
});
