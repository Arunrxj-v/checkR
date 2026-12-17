"""Gemini/Gemma provider: wire contract, images, JSON repair and failures.

All HTTP is mocked with ``httpx.MockTransport``; no live Gemini call is made.
"""

from __future__ import annotations

import base64
import io
import json

import httpx
import pytest
from PIL import Image

from app.ai.base import AIProviderError
from app.ai.gemini import GeminiProvider
from app.ai.types import EvaluationContext
from app.core.config import settings

OCR_JSON = json.dumps(
    {
        "text": "Q1. SYN SYN-ACK ACK",
        "confidence": 0.9,
        "regions": [
            {
                "text": "Q1. SYN SYN-ACK ACK",
                "x0": 0.1,
                "y0": 0.1,
                "x1": 0.9,
                "y1": 0.2,
            }
        ],
    }
)

EVAL_JSON = json.dumps(
    {
        "awarded_marks": 1,
        "confidence": 0.9,
        "reasoning": "The answer mentions SYN.",
        "criteria": [
            {
                "name": "SYN packet",
                "awarded_marks": 1,
                "max_marks": 1,
                "evidence": ["SYN"],
            }
        ],
    }
)

EXTRACT_JSON = json.dumps(
    {
        "exam": {"title": "Networks", "subject": "Networks", "total_marks": 5},
        "questions": [],
        "selection_rules": [],
        "warnings": [],
    }
)


def page_image(width: int = 2400, height: int = 1200) -> bytes:
    image = Image.new("RGB", (width, height), "white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def gemini_response(text: str, *, prompt: int = 11, output: int = 7) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "candidates": [
                {
                    "content": {"role": "model", "parts": [{"text": text}]},
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {
                "promptTokenCount": prompt,
                "candidatesTokenCount": output,
                "totalTokenCount": prompt + output,
            },
        },
    )


def make_provider(handler, **kwargs) -> GeminiProvider:
    kwargs.setdefault("model", "gemma-4-26b-a4b-it")
    kwargs.setdefault("timeout", 5)
    kwargs.setdefault("max_retries", 0)
    return GeminiProvider(transport=httpx.MockTransport(handler), **kwargs)


def evaluation_context() -> EvaluationContext:
    return EvaluationContext(
        question_label="Q1",
        question_text="Explain the TCP three-way handshake.",
        question_type="explanation",
        max_marks=5,
        expected_answer="SYN, SYN-ACK, ACK.",
        guidance=None,
        keywords=["SYN", "ACK"],
        criteria=[{"name": "SYN packet", "description": "Mentions SYN", "max_marks": 1}],
        transcription="The client sends SYN and receives SYN-ACK.",
        ocr_confidence=0.9,
    )


# --------------------------------------------------------------------------- #
# Wire contract
# --------------------------------------------------------------------------- #
async def test_request_uses_header_auth_model_and_json_mode():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return gemini_response(EXTRACT_JSON)

    provider = make_provider(handler)
    try:
        await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()

    assert captured["url"].endswith(
        "/v1beta/models/gemma-4-26b-a4b-it:generateContent"
    )
    # The key never appears in the URL.
    assert "key=" not in captured["url"]
    assert captured["headers"]["x-goog-api-key"] == settings.gemini_api_key
    body = captured["body"]
    assert body["generationConfig"]["responseMimeType"] == "application/json"
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert body["system_instruction"]["parts"][0]["text"] == "system"


async def test_text_success_parses_json():
    provider = make_provider(lambda request: gemini_response(EXTRACT_JSON))
    try:
        parsed = await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert parsed["exam"]["title"] == "Networks"


async def test_image_is_downscaled_jpeg_and_single_inline_part():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return gemini_response(OCR_JSON, prompt=300, output=40)

    provider = make_provider(handler)
    try:
        result = await provider.transcribe_page(page_image(), page_number=1)
    finally:
        await provider.aclose()

    parts = captured["body"]["contents"][0]["parts"]
    images = [part for part in parts if "inline_data" in part]
    assert len(images) == 1
    inline = images[0]["inline_data"]
    assert inline["mime_type"] == "image/jpeg"
    decoded = base64.b64decode(inline["data"])
    with Image.open(io.BytesIO(decoded)) as sent:
        assert sent.format == "JPEG"
        assert max(sent.size) <= 1600
    assert result.text == "Q1. SYN SYN-ACK ACK"
    assert result.prompt_tokens == 300
    assert result.output_tokens == 40
    assert result.provider == "gemini"
    assert result.model == "gemma-4-26b-a4b-it"


async def test_evaluation_uses_evaluation_model_and_reports_tokens():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return gemini_response(EVAL_JSON, prompt=120, output=30)

    provider = make_provider(handler)
    try:
        result = await provider.evaluate_answer(
            evaluation_context(), prompt_version="theory_v2"
        )
    finally:
        await provider.aclose()

    assert result.provider == "gemini"
    assert result.model == "gemma-4-26b-a4b-it"
    assert result.prompt_tokens == 120
    assert result.output_tokens == 30
    assert result.criteria[0].awarded_marks == 1
    assert captured["body"]["generationConfig"]["thinkingConfig"] == {
        "thinkingLevel": "minimal"
    }


async def test_high_thinking_is_selectable_for_evaluation(monkeypatch):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return gemini_response(EVAL_JSON)

    monkeypatch.setattr(settings, "gemini_evaluation_thinking_level", "high")
    provider = make_provider(handler)
    try:
        await provider.evaluate_answer(evaluation_context(), prompt_version="theory_v2")
    finally:
        await provider.aclose()
    assert captured["body"]["generationConfig"]["thinkingConfig"] == {
        "thinkingLevel": "high"
    }


# --------------------------------------------------------------------------- #
# JSON repair and malformed output
# --------------------------------------------------------------------------- #
async def test_malformed_json_gets_one_repair_attempt():
    calls: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(json.loads(request.content))
        if len(calls) == 1:
            return gemini_response("this is not json")
        return gemini_response(EXTRACT_JSON)

    provider = make_provider(handler)
    try:
        parsed = await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert parsed["exam"]["title"] == "Networks"
    assert len(calls) == 2
    repair_text = calls[1]["contents"][0]["parts"][0]["text"]
    assert "previous response was unusable" in repair_text


async def test_malformed_json_twice_reports_raw_preview():
    provider = make_provider(lambda request: gemini_response("still not json " * 80))
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert excinfo.value.kind == "bad_response"
    assert excinfo.value.retryable is False
    assert "first 500 chars" in str(excinfo.value)


async def test_empty_content_fails_clearly():
    provider = make_provider(
        lambda request: httpx.Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": []}, "finishReason": "MAX_TOKENS"}
                ]
            },
        )
    )
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert "MAX_TOKENS" in str(excinfo.value)


# --------------------------------------------------------------------------- #
# Retries and typed failures
# --------------------------------------------------------------------------- #
async def test_429_then_success_honours_retry_after(monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("app.ai.gemini.asyncio.sleep", fake_sleep)
    responses = [
        httpx.Response(429, headers={"Retry-After": "0"}, text="rate limited"),
        gemini_response(EXTRACT_JSON),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return responses.pop(0)

    provider = make_provider(handler, max_retries=1)
    try:
        parsed = await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert parsed["exam"]["title"] == "Networks"
    assert sleeps == [0.0]


async def test_persistent_503_is_a_retryable_batch_pause():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, text="high demand")

    provider = make_provider(handler, max_retries=1)
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert calls == 2
    assert excinfo.value.retryable is True
    assert excinfo.value.kind == "unavailable"


async def test_permanent_400_is_not_retried():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(400, text="bad request")

    provider = make_provider(handler, max_retries=3)
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert calls == 1
    assert excinfo.value.retryable is False


async def test_permanent_403_is_a_config_error():
    provider = make_provider(lambda request: httpx.Response(403, text="forbidden"))
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert excinfo.value.kind == "config"
    assert excinfo.value.retryable is False


async def test_timeout_is_a_typed_retryable_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("timed out", request=request)

    provider = make_provider(handler)
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert excinfo.value.kind == "timeout"
    assert excinfo.value.retryable is True


async def test_missing_key_fails_before_any_request(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", "")
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return gemini_response(EXTRACT_JSON)

    provider = make_provider(handler)
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert calls == 0
    assert excinfo.value.kind == "config"
    assert "GEMINI_API_KEY" in str(excinfo.value)


async def test_health_verifies_models_are_listed():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1beta/models"
        assert request.headers["x-goog-api-key"] == settings.gemini_api_key
        return httpx.Response(
            200,
            json={
                "models": [
                    {"name": "models/gemma-4-26b-a4b-it"},
                    {"name": "models/gemini-2.0-flash"},
                ]
            },
        )

    provider = make_provider(handler)
    try:
        health = await provider.health()
    finally:
        await provider.aclose()
    assert health["status"] == "connected"
    assert health["ok"] is True
    assert health["ocr_model"] == "gemma-4-26b-a4b-it"


async def test_health_lists_available_ids_when_model_missing():
    provider = make_provider(
        lambda request: httpx.Response(
            200, json={"models": [{"name": "models/gemini-2.0-flash"}]}
        )
    )
    try:
        health = await provider.health()
    finally:
        await provider.aclose()
    assert health["status"] == "model_not_installed"
    assert health["ok"] is False
    assert "gemini-2.0-flash" in health["detail"]
    assert "gemma-4-26b-a4b-it" in health["detail"]


async def test_persistent_429_is_rate_limited():
    provider = make_provider(
        lambda request: httpx.Response(429, text="quota"), max_retries=1
    )
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert excinfo.value.kind == "rate_limited"
    assert excinfo.value.retryable is True
