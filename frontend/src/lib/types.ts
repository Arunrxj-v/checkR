// Types mirroring the FastAPI schemas exactly. Kept hand-written (rather than
// generated) so the workspace can reason about every field the UI renders.

export type UserRole =
  | "platform_operator"
  | "institution_admin"
  | "exam_cell"
  | "uploader"
  | "teacher"
  | "chief_examiner"
  | "auditor"
  | "student"
  // Legacy roles retained by the backend for existing deployments.
  | "admin"
  | "evaluator";

export type ExamStatus = "draft" | "active" | "archived";

export type RubricStatus = "draft" | "locked" | "superseded";

export type ProcessingPolicy =
  | "local_only"
  | "hybrid_ocr_local"
  | "hybrid_escalation"
  | "cloud_full";

export type AssignmentRole = "uploader" | "teacher" | "chief_examiner";

export type BatchStatus =
  | "draft"
  | "submitted"
  | "ingesting"
  | "ocr_running"
  | "ocr_complete"
  | "segmenting"
  | "evaluation_running"
  | "evaluation_complete"
  | "ready_for_review"
  | "teacher_review"
  | "review_complete"
  | "results_ready"
  | "published";

export type ScriptStatus =
  | "draft"
  | "submitted"
  | "ingesting"
  | "ocr_running"
  | "ocr_complete"
  | "segmenting"
  | "evaluation_running"
  | "evaluation_complete"
  | "ready_for_review"
  | "teacher_review"
  | "review_complete"
  | "results_ready"
  | "published"
  | "exception";

export type ExceptionStatus = "open" | "resolved" | "waived";

export type PublicationStatus = "draft" | "published" | "reopened";

export type PaperKind = "question_paper" | "answer_key";

export type RubricExtractionStatus =
  | "queued"
  | "extracting"
  | "parsing"
  | "validating"
  | "draft_ready"
  | "failed"
  | "applied"
  | "discarded";

export type SourceMatch = "exact" | "normalized" | "fuzzy" | "missing";

export interface SourceReference {
  document: "question_paper" | "answer_key";
  page: number;
  excerpt: string;
  /** Filled by backend validation; the excerpt is never rewritten. */
  source_match?: SourceMatch | null;
  source_match_score?: number | null;
}

export interface ExtractionCriterion {
  description: string;
  max_marks: number;
  source: SourceReference | null;
}

export interface ExtractionQuestion {
  number: string;
  text: string;
  max_marks: number;
  question_type: string;
  expected_answer: string | null;
  keywords: string[];
  criteria: ExtractionCriterion[];
  selection_group: string | null;
  source: SourceReference;
  confidence: number;
  warnings: string[];
}

export interface SelectionRule {
  group: string;
  choose: number;
  of: number;
  marks: number | null;
}

export interface RubricDraft {
  exam: { title: string | null; subject: string | null; total_marks: number | null };
  questions: ExtractionQuestion[];
  selection_rules: SelectionRule[];
  warnings: string[];
}

export interface ExtractionValidation {
  valid: boolean;
  requires_override: boolean;
  question_count: number;
  computed_total_marks: number;
  extraction_mode?: "single_pass" | "two_pass";
  warnings: string[];
}

export interface ReplacementBlocker {
  code: string;
  message: string;
  actions: string[];
}

export interface BatchReplacementInfo {
  id: string;
  name: string;
  status: string;
  scripts_total: number;
  scripts_with_evaluations: number;
  scripts_with_teacher_reviews: number;
  active: boolean;
  can_delete: boolean;
}

export interface RubricReplacementPreflight {
  can_replace: boolean;
  scripts_total: number;
  scripts_with_evaluations: number;
  scripts_with_teacher_reviews: number;
  active_batches: number;
  blockers: ReplacementBlocker[];
  batches: BatchReplacementInfo[];
}

export interface ApplyToNewExamResult {
  new_exam_id: string;
  source_exam_id: string;
  extraction_id: string;
  question_count: number;
  total_marks: number;
}

export interface BatchDeleteResult {
  batch_id: string;
  deleted: boolean;
  scripts_deleted: number;
  submissions_deleted: number;
  pages_deleted: number;
  answers_deleted: number;
  evaluations_deleted: number;
  teacher_reviews_deleted: number;
  objects_deleted: number;
  object_delete_failures: string[];
  partial_failure: boolean;
}

export interface RubricExtraction {
  id: string;
  exam_id: string;
  status: RubricExtractionStatus;
  provider: string | null;
  model: string | null;
  prompt_version: string | null;
  extraction_mode?: "single_pass" | "two_pass" | null;
  confidence: number | null;
  warnings: string[];
  error: string | null;
  draft: RubricDraft | null;
  validation: ExtractionValidation | null;
  created_at: string;
  applied_at: string | null;
}

export type QuestionType =
  | "short_answer"
  | "long_answer"
  | "definition"
  | "explanation"
  | "numerical"
  | "programming"
  | "diagram"
  | "essay"
  | "other";

export type SubmissionStatus =
  | "uploaded"
  | "processing"
  | "ocr_processing"
  | "answers_detected"
  | "ai_evaluating"
  | "ready_for_review"
  | "reviewed"
  | "completed"
  | "failed";

export type AnswerStatus =
  | "pending"
  | "evaluating"
  | "evaluated"
  | "reviewed"
  | "flagged"
  | "failed";

export type PageStatus = "uploaded" | "preprocessed" | "ocr_done" | "failed";

export type EvaluationStatus = "valid" | "superseded" | "invalid";

export type ConfidenceLevel = "high" | "medium" | "low";

export type ReviewDecision = "accepted" | "overridden" | "flagged" | "unflagged";

export interface User {
  id: string;
  email: string;
  full_name: string;
  role: UserRole;
  department: string | null;
  institution: string | null;
  is_active: boolean;
}

export interface TokenResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
  expires_in: number;
  user: User;
}

/** Public sign-in configuration served by `GET /api/auth/environment`. */
export interface AuthEnvironment {
  environment: string;
  self_registration_enabled: boolean;
}

export interface Page<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface Criterion {
  id: string;
  name: string;
  description: string | null;
  max_marks: number;
  source_reference?: SourceReference | null;
  order_index: number;
}

export interface Question {
  id: string;
  exam_id: string;
  number: number;
  label: string | null;
  text: string;
  max_marks: number;
  question_type: QuestionType;
  expected_answer: string | null;
  keywords: string[];
  guidance: string | null;
  source_reference?: SourceReference | null;
  order_index: number;
  criteria: Criterion[];
}

export interface Exam {
  id: string;
  owner_id: string;
  institution_id: string | null;
  title: string;
  subject: string;
  subject_code: string | null;
  course: string | null;
  academic_year: string | null;
  semester: string | null;
  exam_date: string | null;
  duration_minutes: number | null;
  instructions: string | null;
  status: ExamStatus;
  total_marks: number;
  question_count: number;
  rubric_status: RubricStatus;
  rubric_version: number;
  locked_at: string | null;
  published_at: string | null;
  processing_policy: ProcessingPolicy;
  blind_first_default: boolean;
  has_question_paper: boolean;
  has_answer_key: boolean;
  selection_rules?: SelectionRule[];
  created_at: string;
  updated_at: string;
}

export interface ExamDetail extends Exam {
  questions: Question[];
}

// --------------------------------------------------------------------------- //
// Rubric governance, papers and assignments
// --------------------------------------------------------------------------- //
export interface RubricVersion {
  id: string;
  exam_id: string;
  version: number;
  status: RubricStatus;
  checksum: string;
  locked_at: string | null;
  created_at: string;
}

export interface PaperMetadataEntry {
  uploaded: boolean;
  filename: string | null;
}

export interface ExamPapers {
  question_paper: PaperMetadataEntry;
  answer_key: PaperMetadataEntry;
}

export interface PaperUploadResult {
  kind: PaperKind;
  filename: string | null;
  size_bytes: number;
}

export interface Assignment {
  id: string;
  exam_id: string;
  user_id: string;
  role: AssignmentRole;
  user_email: string | null;
  user_name: string | null;
  created_at: string;
}

// --------------------------------------------------------------------------- //
// Batch intake
// --------------------------------------------------------------------------- //
export interface Batch {
  id: string;
  exam_id: string;
  name: string;
  status: BatchStatus;
  display_status?: string | null;
  needs_attention?: boolean;
  open_exceptions?: number;
  total_scripts: number;
  ready_scripts: number;
  exception_scripts: number;
  submitted_at: string | null;
  completed_at: string | null;
  created_at: string;
}

export interface BatchScript {
  id: string;
  submission_id: string;
  student_name: string | null;
  student_roll: string | null;
  page_count: number;
  missing_pages: number[];
  sort_order: number;
  status: ScriptStatus;
  assigned_teacher_id: string | null;
  error_message: string | null;
  original_filename: string | null;
}

export interface BatchException {
  id: string;
  batch_id: string;
  script_id: string | null;
  stage: string;
  code: string;
  message: string;
  details?: Record<string, unknown>;
  severity: string;
  status: ExceptionStatus;
  resolution_note: string | null;
  created_at: string;
}

export interface BatchDetail extends Batch {
  scripts: BatchScript[];
  exceptions: BatchException[];
}

export interface BatchProgress {
  batch_id: string;
  status: BatchStatus;
  display_status?: string | null;
  needs_attention?: boolean;
  total_scripts: number;
  ready_scripts?: number;
  by_status: Record<string, number>;
  open_exceptions: number;
  updated_at: string;
}

/** One entry of the multipart `manifest` field accepted by `POST /batches/{id}/scripts`. */
export interface BatchManifestEntry {
  filename: string;
  student_name?: string;
  student_roll?: string;
  page_count?: number;
  missing_pages?: number[];
}

export interface BatchScriptUpdate {
  student_name?: string | null;
  student_roll?: string | null;
  page_count?: number;
  missing_pages?: number[];
  sort_order?: number;
  assigned_teacher_id?: string | null;
}

// --------------------------------------------------------------------------- //
// Teacher review queue
// --------------------------------------------------------------------------- //
export interface ReviewQueueItem {
  script_id: string | null;
  submission_id: string;
  exam_id: string;
  exam_title: string;
  student_name: string | null;
  student_roll: string | null;
  status: string;
  page_count: number;
  answer_count: number;
  reviewed_count: number;
  flagged_count: number;
}

export interface ReviewSubmitResult {
  submission_id: string;
  script_id: string | null;
  status: string;
  teacher_total: number;
  answer_count: number;
}

// --------------------------------------------------------------------------- //
// Publication & student results
// --------------------------------------------------------------------------- //
export interface PublicationReadiness {
  exam_id: string;
  total_scripts: number;
  review_complete: number;
  unresolved_exceptions: number;
  unreviewed_answers: number;
  ready: boolean;
  reasons: string[];
}

export interface Publication {
  id: string | null;
  exam_id: string;
  status: PublicationStatus;
  version: number;
  published_at: string | null;
  reopened_at: string | null;
  reopen_reason: string | null;
  readiness: PublicationReadiness;
}

export interface StudentResult {
  exam_id: string;
  exam_title: string;
  student_roll: string | null;
  total_marks: number;
  max_marks: number;
  percentage: number | null;
  published_at: string | null;
}

export interface Revaluation {
  id: string;
  exam_id: string;
  status: string;
  reason: string;
  created_at: string;
}

export interface ExamStats {
  exam_id: string;
  submission_count: number;
  completed_count: number;
  in_review_count: number;
  processing_count: number;
  failed_count: number;
  pending_review_count: number;
  flagged_answer_count: number;
  average_percentage: number | null;
  max_total_marks: number;
}

export interface SubmissionPage {
  id: string;
  page_number: number;
  width: number | null;
  height: number | null;
  status: PageStatus;
  ocr_confidence: number | null;
  rotation_degrees: number;
  deskew_angle: number | null;
  error_message: string | null;
  has_thumbnail: boolean;
}

export interface Submission {
  id: string;
  exam_id: string;
  student_name: string | null;
  student_roll: string | null;
  status: SubmissionStatus;
  page_count: number;
  processed_page_count: number;
  max_total_marks: number;
  ai_total_marks: number;
  final_total_marks: number;
  ai_confidence: number | null;
  flagged_count: number;
  original_filename: string | null;
  error_message: string | null;
  created_at: string;
  updated_at: string;
}

export interface SubmissionDetail extends Submission {
  pages: SubmissionPage[];
  answer_count: number;
  evaluated_count: number;
  reviewed_count: number;
}

export interface SubmissionStatusOut {
  id: string;
  status: SubmissionStatus;
  page_count: number;
  processed_page_count: number;
  answer_count: number;
  evaluated_count: number;
  flagged_count: number;
  error_message: string | null;
  stage_message: string | null;
}

export interface Answer {
  id: string;
  submission_id: string;
  question_id: string;
  order_index: number;
  status: AnswerStatus;
  transcription: string | null;
  ocr_confidence: number | null;
  is_handwriting_uncertain: boolean;
  max_marks: number;
  ai_score: number | null;
  ai_confidence: number | null;
  ai_confidence_level: ConfidenceLevel | null;
  teacher_score: number | null;
  final_score: number | null;
  teacher_comment: string | null;
  is_flagged: boolean;
  flag_reason: string | null;
  is_reviewed: boolean;
  error_message: string | null;
  /** Manuscript pages this answer was detected on, ascending (1-based). */
  page_numbers: number[];
  /** True when the page association could not be confirmed from detection. */
  page_mapping_uncertain: boolean;
}

export interface AnswerRegion {
  id: string;
  page_id: string;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
  label: string | null;
  confidence: number | null;
}

/** One manuscript page an answer appears on, with the regions detected on it. */
export interface AnswerPage {
  page_id: string;
  page_number: number;
  regions: AnswerRegion[];
  uncertain: boolean;
}

export interface EvaluationCriterion {
  id: string;
  name: string;
  max_marks: number;
  awarded_marks: number;
  satisfied: boolean;
  comment: string | null;
  order_index: number;
  /** Verbatim quotes from the student's answer justifying the award. */
  evidence: string[];
  /** Rubric elements the answer did not cover. */
  missing_elements: string[];
  /** The model asked a human to double-check this criterion. */
  needs_human_review: boolean;
}

export interface Evaluation {
  id: string;
  answer_id: string;
  provider: string;
  model: string;
  model_version: string | null;
  /** The OCR model whose transcription this evaluation graded. */
  ocr_model: string | null;
  /** When the OCR pass feeding this evaluation completed. */
  ocr_completed_at: string | null;
  prompt_version: string;
  engine_version: string;
  is_mock: boolean;
  status: EvaluationStatus;
  awarded_marks: number;
  max_marks: number;
  confidence: number;
  confidence_level: ConfidenceLevel;
  reasoning: string;
  strengths: string[];
  gaps: string[];
  contradictions: string[];
  flags: string[];
  validation_notes: string[];
  criteria: EvaluationCriterion[];
  /** The model asked for a human check of this result. */
  needs_human_review: boolean;
  /** Wall-clock inference time of the evaluation request. */
  processing_duration_ms: number | null;
  created_at: string;
  /** Alias of `created_at` — when the evaluation completed. */
  evaluation_completed_at: string | null;
}

/** Provenance of the OCR pass that produced an answer's transcription. */
export interface OcrProvenance {
  model: string | null;
  provider: string | null;
  prompt_version: string | null;
  confidence: number | null;
  duration_ms: number | null;
  /** The model's own report: completed | partial | unreadable | unknown. */
  ocr_status: string | null;
  is_mock: boolean;
  completed_at: string | null;
}

export interface Review {
  id: string;
  answer_id: string;
  evaluation_id: string | null;
  reviewer_id: string | null;
  decision: ReviewDecision;
  ai_score: number | null;
  teacher_score: number | null;
  comment: string | null;
  reason: string | null;
  created_at: string;
}

export interface MarkingSchemeEntry {
  id: string;
  name: string;
  description: string | null;
  max_marks: number;
  order_index: number;
}

export interface AnswerDetail extends Answer {
  regions: AnswerRegion[];
  /** Ordered page mapping the workspace drives the manuscript viewer with. */
  pages: AnswerPage[];
  /**
   * `regions` (observed) | `detection_meta` (best effort) |
   * `examiner` (teacher-corrected) | `unknown`.
   */
  page_mapping_source: string | null;
  /** OCR provenance for this answer's transcription (model, timing, status). */
  ocr: OcrProvenance | null;
  question_label: string | null;
  question_text: string | null;
  question_type: QuestionType | null;
  expected_answer: string | null;
  guidance: string | null;
  keywords: string[];
  marking_scheme: MarkingSchemeEntry[];
  evaluation: Evaluation | null;
  reviews: Review[];
}

export interface ResultRow {
  answer_id: string;
  question_id: string;
  question_label: string;
  question_text: string;
  max_marks: number;
  ai_score: number | null;
  teacher_score: number | null;
  final_score: number | null;
  ai_confidence: number | null;
  is_reviewed: boolean;
  is_flagged: boolean;
  status: AnswerStatus;
}

export interface SubmissionResult {
  submission_id: string;
  exam_id: string;
  student_name: string | null;
  student_roll: string | null;
  status: string;
  max_total_marks: number;
  ai_total_marks: number;
  final_total_marks: number;
  percentage: number | null;
  reviewed_count: number;
  flagged_count: number;
  total_answers: number;
  rows: ResultRow[];
  generated_at: string;
}

export interface ExamResultOverview {
  exam_id: string;
  submission_count: number;
  completed_count: number;
  average_percentage: number | null;
  highest_percentage: number | null;
  lowest_percentage: number | null;
  rows: Array<{
    submission_id: string;
    student_name: string | null;
    student_roll: string | null;
    status: SubmissionStatus;
    max_total_marks: number;
    ai_total_marks: number;
    final_total_marks: number;
    percentage: number | null;
    flagged_count: number;
  }>;
}

export interface Job {
  id: string;
  job_type: string;
  status: string;
  submission_id: string | null;
  answer_id: string | null;
  page_id: string | null;
  attempts: number;
  max_attempts: number;
  error_message: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}

export interface AuditLogEntry {
  id: string;
  action: string;
  entity_type: string;
  entity_id: string | null;
  actor_email: string | null;
  actor_role: string | null;
  description: string | null;
  old_value: Record<string, unknown> | null;
  new_value: Record<string, unknown> | null;
  reason: string | null;
  created_at: string;
}

/** One model row of the Settings screen (real per-model runtime state). */
export interface AiModelStatus {
  name: string;
  /** Short human label derived from the model name, e.g. "Qwen3-VL 2B". */
  label: string;
  role: "ocr" | "evaluation" | string;
  installed: boolean | null;
  loaded: boolean | null;
  /** Whether the model accepts image input (null when unverified). */
  vision_capable: boolean | null;
  /** connected | model_loading | processing | model_not_installed | … */
  status: string;
  detail: string;
  /** Present after a probe: whether this model's real inference succeeded. */
  ok?: boolean;
  inference_ok?: boolean | null;
  inference_ms?: number | null;
}

export interface AppSettings {
  app_name: string;
  environment: string;
  version: string;
  ai: {
    provider: string;
    /** Human label for the provider itself, e.g. "Ollama Local AI". */
    provider_display_name: string;
    model: string;
    /** Human label for the configured model, e.g. "Qwen2.5 1.5B · Local". */
    display_name: string;
    /** The vision model that reads answer-sheet pages. */
    ocr_model: string;
    /** The text model that grades transcribed answers. */
    evaluation_model: string;
    /** Per-model runtime state: `models.ocr` / `models.evaluation`. */
    models: Record<string, AiModelStatus>;
    is_mock: boolean;
    /**
     * Live health-check state from the backend:
     * connected | model_loading | processing | ready | unavailable | error |
     * model_not_installed | inference_error
     */
    status: string;
    /** Actionable explanation, e.g. "Run: ollama pull gemma3:4b". */
    detail: string;
    available: boolean;
    /** Ollama reachable (independent of inference verification). */
    connected: boolean;
    model_installed: boolean | null;
    /** Model resident in memory (null when unknown). */
    model_loaded: boolean | null;
    /** Model accepts image input (null when unverified). */
    vision_capable: boolean | null;
    /** Tri-state: null until a real inference request has been made. */
    inference_ok: boolean | null;
    inference_ms: number | null;
    inference_checked_at: string | null;
    checked_at: string;
    base_url: string;
    ocr_enabled: boolean;
    evaluation_enabled: boolean;
    ocr_available: boolean;
    evaluation_available: boolean;
    ocr_detail: string;
    evaluation_detail: string;
    confidence_high: number;
    confidence_medium: number;
  };
  openclaw: {
    agent: string;
    demo_only: boolean;
    base_url: string;
    ocr_model: string;
    evaluation_model: string;
    extraction_model: string;
  } | null;
  rubric_extraction: {
    provider: string;
    model: string;
    prompt_version: string;
    timeout: number;
    num_ctx: number;
    num_predict: number;
    temperature: number;
    think: boolean;
    keep_alive: string;
  };
  storage: { provider: string };
  uploads: {
    max_upload_mb: number;
    max_submission_pages: number;
    accepted_types: string[];
  };
  question_types: string[];
}

export interface Health {
  status: string;
  app: string;
  version: string;
  environment: string;
  database: string;
  storage: Record<string, unknown>;
  ai: Record<string, unknown>;
  warnings: string[];
}
