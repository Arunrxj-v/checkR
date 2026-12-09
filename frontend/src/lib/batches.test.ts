import { describe, expect, it } from "vitest";

import { buildBatchManifest, parsePageList } from "./batches";

describe("parsePageList", () => {
  it("parses commas, spaces and ranges into sorted unique pages", () => {
    expect(parsePageList("3, 1 5-7 6")).toEqual({ pages: [1, 3, 5, 6, 7], invalid: [] });
  });

  it("reports malformed tokens and non-positive pages", () => {
    expect(parsePageList("0, two, 4")).toEqual({ pages: [4], invalid: ["0", "two"] });
    expect(parsePageList("7-4").invalid).toEqual(["7-4"]);
  });

  it("treats an empty list as no missing pages", () => {
    expect(parsePageList("  ")).toEqual({ pages: [], invalid: [] });
  });
});

describe("buildBatchManifest", () => {
  it("builds one manifest entry per upload with trimmed mapping metadata", () => {
    const result = buildBatchManifest([
      {
        filename: "scripts/alice.pdf",
        studentName: "  Alice Rao ",
        studentRoll: " CS21 ",
        pageCount: "4",
        missingPages: "2, 4",
      },
      {
        filename: "bob.jpg",
        studentName: "",
        studentRoll: "CS22",
        pageCount: 1,
        missingPages: "",
      },
    ]);

    expect(result.valid).toBe(true);
    expect(result.errors).toEqual([]);
    expect(result.entries).toEqual([
      {
        filename: "alice.pdf",
        student_name: "Alice Rao",
        student_roll: "CS21",
        page_count: 4,
        missing_pages: [2, 4],
      },
      {
        filename: "bob.jpg",
        student_roll: "CS22",
        page_count: 1,
      },
    ]);
  });

  it("requires a roll and a positive whole page count per file", () => {
    const result = buildBatchManifest([
      { filename: "one.pdf", studentName: "One", pageCount: "0" },
      { filename: "two.pdf", studentName: "Two", studentRoll: "R2", pageCount: "" },
      { filename: "three.pdf", studentName: "Three", studentRoll: "R3", pageCount: "2.5" },
    ]);

    expect(result.valid).toBe(false);
    expect(result.errors).toEqual([
      "one.pdf: student roll number is required.",
      "one.pdf: page count must be a whole number of at least 1.",
      "two.pdf: page count must be a whole number of at least 1.",
      "three.pdf: page count must be a whole number of at least 1.",
    ]);
  });

  it("rejects duplicate filenames and missing-page range mistakes", () => {
    const result = buildBatchManifest([
      {
        filename: "dup.pdf",
        studentRoll: "R1",
        pageCount: "3",
        missingPages: "5",
      },
      {
        filename: "DUP.pdf",
        studentRoll: "R2",
        pageCount: "2",
        missingPages: "1, x",
      },
    ]);

    expect(result.valid).toBe(false);
    expect(result.errors).toContain("Duplicate filename in this upload: DUP.pdf.");
    expect(result.errors).toContain(
      "dup.pdf: missing page(s) 5 fall outside the 3-page script.",
    );
    expect(result.errors).toContain("DUP.pdf: invalid missing page(s): x.");
  });

  it("refuses an empty selection", () => {
    expect(buildBatchManifest([])).toEqual({
      entries: [],
      errors: ["Select at least one script file to upload."],
      valid: false,
    });
  });
});
