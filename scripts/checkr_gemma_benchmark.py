#!/usr/bin/env python3
"""OCR/evaluation benchmark for the Gemini (Gemma 4 26B A4B) provider.

Runs the same synthetic pages through two OCR paths and reports character
error rate, exact-match rate, schema-valid JSON rate, latency percentiles and
token usage. Optionally evaluates one rubric fixture with both providers.

Only generated pages are used - never student scripts.

    python scripts/checkr_gemma_benchmark.py --gemini-pages 10 --ollama-pages 3
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import statistics
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from app.ai.base import AIProviderError  # noqa: E402
from app.ai.gemini import GeminiProvider  # noqa: E402
from app.ai.types import EvaluationContext  # noqa: E402

LINES = [
    "Q1. The TCP three-way handshake uses SYN, SYN-ACK and ACK.",
    "Q2. A /26 network has 64 addresses and 62 usable hosts.",
    "Q3. Article 21 protects life and personal liberty.",
    "Q4. The President is elected by an electoral college.",
    "Q5. Habeas corpus protects against unlawful detention.",
]


def _font(size: int):
    for path in (
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def synthetic_page(index: int) -> tuple[bytes, str]:
    """Return (png bytes, reference text) for one deterministic page."""
    selected = LINES[index % len(LINES)]
    extra = f"Page {index + 1}"
    image = Image.new("RGB", (1200, 700), "white")
    draw = ImageDraw.Draw(image)
    draw.text((50, 80), selected, fill="black", font=_font(34))
    draw.text((50, 200), extra, fill="black", font=_font(30))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    reference = f"{selected}\n{extra}"
    return buffer.getvalue(), reference


def char_error_rate(reference: str, hypothesis: str) -> float:
    ref = " ".join(reference.upper().split())
    hyp = " ".join(hypothesis.upper().split())
    if not ref:
        return 0.0 if not hyp else 1.0
    previous = list(range(len(hyp) + 1))
    for i, ref_char in enumerate(ref, start=1):
        current = [i]
        for j, hyp_char in enumerate(hyp, start=1):
            current.append(
                min(
                    previous[j] + 1,
                    current[j - 1] + 1,
                    previous[j - 1] + (ref_char != hyp_char),
                )
            )
        previous = current
    return previous[-1] / len(ref)


def exact_match(reference: str, hypothesis: str) -> bool:
    return " ".join(reference.upper().split()) == " ".join(hypothesis.upper().split())


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(fraction * (len(ordered) - 1))))
    return ordered[index]


async def run_ocr(provider, name: str, pages: int) -> dict:
    latencies: list[float] = []
    cers: list[float] = []
    exact = 0
    valid = 0
    failures: list[str] = []
    prompt_tokens = 0
    output_tokens = 0
    for index in range(pages):
        image, reference = synthetic_page(index)
        started = time.perf_counter()
        try:
            result = await provider.transcribe_page(image, page_number=index + 1)
        except AIProviderError as exc:
            failures.append(f"page {index + 1}: {exc}")
            continue
        latency = time.perf_counter() - started
        latencies.append(latency)
        cer = char_error_rate(reference, result.text)
        cers.append(cer)
        exact += int(exact_match(reference, result.text))
        valid += 1  # RawOCR validation passed inside the provider
        prompt_tokens += result.prompt_tokens or 0
        output_tokens += result.output_tokens or 0
        print(
            f"[{name}] page {index + 1}/{pages} {latency:.1f}s cer={cer:.3f}",
            flush=True,
        )
    return {
        "provider": name,
        "pages_requested": pages,
        "pages_ok": len(latencies),
        "failures": failures,
        "schema_valid_rate": (valid / pages) if pages else 0.0,
        "exact_match_rate": (exact / pages) if pages else 0.0,
        "mean_cer": statistics.mean(cers) if cers else None,
        "latency_p50_s": percentile(latencies, 0.5),
        "latency_p95_s": percentile(latencies, 0.95),
        "prompt_tokens": prompt_tokens,
        "output_tokens": output_tokens,
        "tokens_per_page": ((prompt_tokens + output_tokens) / len(latencies)) if latencies else None,
    }


def rubric_context() -> EvaluationContext:
    return EvaluationContext(
        question_label="Q1",
        question_text="Explain the TCP three-way handshake.",
        question_type="explanation",
        max_marks=5,
        expected_answer="SYN, SYN-ACK, ACK in order, to establish a connection.",
        guidance=None,
        keywords=["SYN", "SYN-ACK", "ACK"],
        criteria=[
            {"name": "SYN", "description": "Client sends SYN", "max_marks": 1},
            {"name": "SYN-ACK", "description": "Server replies SYN-ACK", "max_marks": 1},
            {"name": "ACK", "description": "Client acknowledges", "max_marks": 1},
            {"name": "Order", "description": "Correct order", "max_marks": 1},
            {"name": "Purpose", "description": "Explains purpose", "max_marks": 1},
        ],
        transcription=(
            "The client sends SYN, the server answers SYN-ACK and the client "
            "sends ACK. This establishes a reliable connection."
        ),
        ocr_confidence=0.95,
    )


async def run_rubric(provider, name: str) -> dict:
    context = rubric_context()
    started = time.perf_counter()
    try:
        result = await provider.evaluate_answer(context, prompt_version="theory_v2")
    except AIProviderError as exc:
        return {"provider": name, "error": str(exc)}
    latency = time.perf_counter() - started
    awards = {item.name: item.awarded_marks for item in result.criteria}
    return {
        "provider": name,
        "latency_s": round(latency, 2),
        "awarded_marks": result.awarded_marks,
        "confidence": result.confidence,
        "criteria": awards,
        "prompt_tokens": result.prompt_tokens,
        "output_tokens": result.output_tokens,
    }


async def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--gemini-pages", type=int, default=10)
    parser.add_argument("--ollama-pages", type=int, default=0)
    parser.add_argument("--rubric", action="store_true")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    results: dict = {}
    if args.gemini_pages > 0 or args.rubric:
        gemini = GeminiProvider()
        try:
            if args.gemini_pages > 0:
                results["gemini_ocr"] = await run_ocr(
                    gemini, "gemini", args.gemini_pages
                )
            if args.rubric:
                results["gemini_rubric"] = await run_rubric(gemini, "gemini")
        finally:
            await gemini.aclose()

    if args.ollama_pages > 0:
        from app.ai.ollama import OllamaProvider

        ollama = OllamaProvider()
        try:
            results["ollama_ocr"] = await run_ocr(ollama, "ollama", args.ollama_pages)
            if args.rubric:
                results["ollama_rubric"] = await run_rubric(ollama, "ollama")
        finally:
            await ollama.aclose()

    if results.get("gemini_rubric") and results.get("ollama_rubric"):
        gem = results["gemini_rubric"].get("criteria") or {}
        oll = results["ollama_rubric"].get("criteria") or {}
        shared = set(gem) & set(oll)
        results["criterion_agreement"] = (
            sum(1 for key in shared if gem[key] == oll[key]) / len(shared)
            if shared
            else None
        )

    print(json.dumps(results, indent=2, default=str))
    if args.out:
        Path(args.out).write_text(json.dumps(results, indent=2, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
