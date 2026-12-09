// Pure helpers for the batch intake manifest.
//
// The API accepts a multipart `manifest` field: a JSON array whose entries must
// line up with the uploaded files by filename. Building and validating that
// payload here keeps the upload form honest before a single byte is sent.

import type { BatchManifestEntry } from "./types";

export interface BatchManifestDraft {
  filename: string;
  studentName?: string;
  studentRoll?: string;
  /** Raw form value; kept as text so empty input is distinguishable from 0. */
  pageCount?: string | number;
  /** Comma/space separated pages, ranges such as `2-4` accepted. */
  missingPages?: string;
}

export interface ParsedPageList {
  pages: number[];
  invalid: string[];
}

export interface BatchManifestResult {
  entries: BatchManifestEntry[];
  errors: string[];
  valid: boolean;
}

/** Parse `1, 2, 5-7` into a sorted, de-duplicated page list. */
export function parsePageList(value: string | undefined | null): ParsedPageList {
  const pages = new Set<number>();
  const invalid: string[] = [];
  const parts = (value ?? "")
    .split(/[\s,]+/)
    .map((part) => part.trim())
    .filter(Boolean);

  for (const part of parts) {
    const range = /^(\d+)\s*-\s*(\d+)$/.exec(part);
    if (range) {
      const start = Number(range[1]);
      const end = Number(range[2]);
      if (!Number.isInteger(start) || !Number.isInteger(end) || start < 1 || end < start) {
        invalid.push(part);
        continue;
      }
      // A manuscript is never thousands of pages; cap absurd ranges rather
      // than blocking the main thread.
      if (end - start > 1000) {
        invalid.push(part);
        continue;
      }
      for (let page = start; page <= end; page += 1) pages.add(page);
      continue;
    }
    const single = /^\d+$/.exec(part);
    if (!single) {
      invalid.push(part);
      continue;
    }
    const page = Number(part);
    if (page < 1) invalid.push(part);
    else pages.add(page);
  }

  return { pages: [...pages].sort((a, b) => a - b), invalid };
}

function baseFilename(filename: string): string {
  const trimmed = filename.trim();
  const parts = trimmed.split(/[\\/]/);
  return (parts[parts.length - 1] ?? "").trim();
}

function parsePageCount(value: string | number | undefined): number | null {
  if (value === undefined || value === null || String(value).trim() === "") return null;
  const count = Number(value);
  return Number.isInteger(count) && count > 0 ? count : null;
}

/**
 * Build the manifest payload and the human-readable validation errors.
 *
 * A candidate rolled up twice, a missing roll, a zero page count or an
 * out-of-range missing page are all caught here so the upload fails locally
 * with a precise message.
 */
export function buildBatchManifest(drafts: BatchManifestDraft[]): BatchManifestResult {
  const errors: string[] = [];
  const entries: BatchManifestEntry[] = [];
  const seenFilenames = new Map<string, string>();

  if (drafts.length === 0) {
    errors.push("Select at least one script file to upload.");
  }

  for (const draft of drafts) {
    const filename = baseFilename(draft.filename);
    const label = filename || "Unnamed file";
    if (!filename) {
      errors.push("Each upload needs a filename.");
    } else {
      const key = filename.toLowerCase();
      const previous = seenFilenames.get(key);
      if (previous) {
        errors.push(`Duplicate filename in this upload: ${filename}.`);
      } else {
        seenFilenames.set(key, filename);
      }
    }

    const studentName = draft.studentName?.trim() || undefined;
    const studentRoll = draft.studentRoll?.trim() || undefined;
    const pageCount = parsePageCount(draft.pageCount);
    const pageList = parsePageList(draft.missingPages);

    if (!studentRoll) {
      errors.push(`${label}: student roll number is required.`);
    }
    if (pageCount === null) {
      errors.push(`${label}: page count must be a whole number of at least 1.`);
    }
    if (pageList.invalid.length > 0) {
      errors.push(`${label}: invalid missing page(s): ${pageList.invalid.join(", ")}.`);
    }
    if (pageCount !== null) {
      const outside = pageList.pages.filter((page) => page > pageCount);
      if (outside.length > 0) {
        errors.push(
          `${label}: missing page(s) ${outside.join(", ")} fall outside the ${pageCount}-page script.`,
        );
      }
    }

    entries.push({
      filename,
      ...(studentName ? { student_name: studentName } : {}),
      ...(studentRoll ? { student_roll: studentRoll } : {}),
      ...(pageCount !== null ? { page_count: pageCount } : {}),
      ...(pageList.pages.length > 0 ? { missing_pages: pageList.pages } : {}),
    });
  }

  return { entries, errors, valid: errors.length === 0 };
}
