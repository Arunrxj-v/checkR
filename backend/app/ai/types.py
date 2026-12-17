"""Provider-agnostic value objects returned by the AI layer.

These dataclasses are what the rest of the application depends on. Concrete
providers (ollama, mock, Gemini, OpenAI, Anthropic, local) translate their own
wire formats into these types, so no provider-specific shape leaks into services.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class OCRPageResult:
    """Handwriting recognition output for a single page."""

    text: str
    confidence: float | None = None
    regions: list[dict] = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    model: str = ""
    provider: str = ""
    prompt_version: str = ""
    is_mock: bool = False
    #: Question blocks the model located on this page. Each entry:
    #: ``{question_number, transcription, started_on_previous_page,
    #: continues_on_next_page, regions, uncertain_segments, confidence}``.
    detected_answers: list[dict] = field(default_factory=list)
    diagrams: list[dict] = field(default_factory=list)
    unreadable_regions: list[dict] = field(default_factory=list)
    #: True when the model believes a human must look at this page.
    manual_review_required: bool = False
    #: Wall-clock inference time for this page (None when not measured).
    duration_ms: int | None = None
    #: Exact provider-reported token counts, when the provider returns them.
    prompt_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(slots=True)
class CriterionOutcome:
    """Outcome for one marking-scheme criterion."""

    name: str
    max_marks: float
    awarded_marks: float
    satisfied: bool
    comment: str | None = None
    #: Short quotes from the student's answer that justify the award.
    evidence: list[str] = field(default_factory=list)
    #: Rubric elements the answer did not cover.
    missing_elements: list[str] = field(default_factory=list)
    #: True when the model wants a human to double-check this criterion.
    needs_human_review: bool = False


@dataclass(slots=True)
class AnswerEvaluationResult:
    """Structured evaluation of one answer against one question's scheme."""

    awarded_marks: float
    max_marks: float
    confidence: float
    reasoning: str
    criteria: list[CriterionOutcome] = field(default_factory=list)
    strengths: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)
    contradictions: list[str] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)
    raw: dict = field(default_factory=dict)
    provider: str = ""
    model: str = ""
    prompt_version: str = ""
    is_mock: bool = False
    validation_notes: list[str] = field(default_factory=list)
    #: The model explicitly asked for human review of this evaluation.
    needs_human_review: bool = False
    #: Wall-clock inference time (None when not measured).
    duration_ms: int | None = None
    #: Exact provider-reported token counts, when the provider returns them.
    prompt_tokens: int | None = None
    output_tokens: int | None = None


@dataclass(slots=True)
class EvaluationContext:
    """Everything the model is allowed to see when grading one answer.

    Images are only attached when the configured evaluation model accepts
    them (the Qwen2.5 evaluator is text-only and grades from the OCR
    transcription); providers decide per capability, never by assumption.
    """

    question_label: str
    question_text: str
    question_type: str
    max_marks: float
    expected_answer: str | None
    guidance: str | None
    keywords: list[str]
    criteria: list[dict]  # [{name, description, max_marks}]
    transcription: str
    ocr_confidence: float | None
    images: list[bytes] = field(default_factory=list)
    submission_ref: str = ""
