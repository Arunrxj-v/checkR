"""Opt-in live Gemini/Gemma smoke test.

Real-provider tests never run in the normal suite. Enable explicitly:

    RUN_LIVE_GEMINI=1 pytest tests/test_gemini_integration.py -q -s

Uses only a tiny synthetic page with known text. Never send real student
scripts or identifiable exam data to the free tier.
"""

from __future__ import annotations

import io
import os
import time

import pytest
from PIL import Image, ImageDraw, ImageFont

from app.ai.gemini import GeminiProvider
from app.core.config import settings
from app.schemas.extraction import RubricDraft

LIVE = os.environ.get("RUN_LIVE_GEMINI") == "1" and bool(
    (settings.gemini_api_key or "").strip()
)

pytestmark = pytest.mark.skipif(
    not LIVE,
    reason="live Gemini tests are opt-in (RUN_LIVE_GEMINI=1 with GEMINI_API_KEY)",
)

KNOWN_TEXT = "CHECKR GEMMA4 OK"


def _font(size: int):
    for path in (
        "/System/Library/Fonts/Supplemental/Bradley Hand Bold.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def synthetic_page() -> bytes:
    image = Image.new("RGB", (900, 400), "white")
    draw = ImageDraw.Draw(image)
    draw.text((40, 60), KNOWN_TEXT, fill="black", font=_font(48))
    draw.text((40, 160), "Q1. SYN SYN-ACK ACK", fill="black", font=_font(40))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


async def test_live_ocr_recognises_known_text():
    provider = GeminiProvider()
    try:
        started = time.perf_counter()
        result = await provider.transcribe_page(
            synthetic_page(), page_number=1, prompt_version="handwriting_v3"
        )
        elapsed = time.perf_counter() - started
    finally:
        await provider.aclose()

    normalised = " ".join(result.text.upper().split())
    assert "CHECKR GEMMA4 OK" in normalised, result.text
    print(
        f"\n[live OCR] model={result.model} latency={elapsed:.1f}s "
        f"prompt_tokens={result.prompt_tokens} output_tokens={result.output_tokens} "
        f"confidence={result.confidence} text={result.text[:200]!r}"
    )


async def test_live_tiny_rubric_json_validates():
    provider = GeminiProvider()
    system = (
        "Extract an examination rubric. Return ONLY JSON matching this shape: "
        '{"exam":{"title":string|null,"subject":string|null,"total_marks":number|null},'
        '"questions":[{"number":string,"text":string,"max_marks":number,'
        '"question_type":"short_answer"|"long_answer"|"definition"|"explanation"|'
        '"numerical"|"programming"|"diagram"|"essay"|"other",'
        '"expected_answer":string|null,"keywords":[string],'
        '"criteria":[{"description":string,"max_marks":number,"source":null}],'
        '"selection_group":null,"source":{"document":"question_paper",'
        '"page":1,"excerpt":string},"confidence":number,"warnings":[string]}],'
        '"selection_rules":[],"warnings":[string]}'
    )
    user = (
        "QUESTION PAPER: Q1. Explain the TCP three-way handshake. [5]\n"
        "ANSWER KEY: SYN 1, SYN-ACK 1, ACK 1, correct order 1, purpose 1."
    )
    try:
        started = time.perf_counter()
        raw = await provider.extract_rubric(system=system, user=user)
        elapsed = time.perf_counter() - started
    finally:
        await provider.aclose()

    draft = RubricDraft.model_validate(raw)
    assert draft.questions, raw
    print(
        f"\n[live rubric] model={provider.model} latency={elapsed:.1f}s "
        f"questions={len(draft.questions)} "
        f"criteria={sum(len(q.criteria) for q in draft.questions)} "
        f"total_marks={sum(q.max_marks for q in draft.questions)}"
    )
