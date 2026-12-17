"""OpenClaw Gateway provider: wire contract, stage models and failure modes.

All HTTP is mocked with ``httpx.MockTransport``; no Gateway call is made.
"""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.ai.base import AIProviderError
from app.ai.factory import assert_openclaw_allowed
from app.ai.openclaw import OpenClawProvider
from app.ai.types import EvaluationContext
from app.core.config import settings

IMAGE = b"\x89PNG\r\n\x1a\nfake-png-bytes"
OCR_MODEL = "opencode-go/gpt-6-luna"
EVAL_MODEL = "opencode-go/gpt-6-luna"
EXTRACT_MODEL = "opencode-go/gpt-6-luna"


def make_provider(handler, **kwargs) -> OpenClawProvider:
    kwargs.setdefault("base_url", "http://openclaw.test/v1")
    kwargs.setdefault("api_key", "test-gateway-token")
    kwargs.setdefault("agent", "checkr-worker")
    kwargs.setdefault("ocr_model", OCR_MODEL)
    kwargs.setdefault("evaluation_model", EVAL_MODEL)
    kwargs.setdefault("extraction_model", EXTRACT_MODEL)
    kwargs.setdefault("timeout", 5)
    kwargs.setdefault("max_retries", 0)
    return OpenClawProvider(transport=httpx.MockTransport(handler), **kwargs)


def chat_response(content: object) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "chatcmpl_test",
            "object": "chat.completion",
            "model": "openclaw/checkr-worker",
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": content}}
            ],
        },
    )


OCR_JSON = json.dumps(
    {
        "text": "Q1. SYN SYN-ACK ACK",
        "confidence": 0.9,
        "lines": [
            {"text": "Q1. SYN SYN-ACK ACK", "bbox": [0.1, 0.1, 0.9, 0.2]}
        ],
    }
)

EVAL_JSON = json.dumps(
    {
        "criteria": [
            {
                "criterion": "SYN packet",
                "max_marks": 1,
                "suggested_marks": 1,
                "evidence": "SYN",
                "missing": [],
                "reasoning": "The transcript mentions SYN.",
            }
        ],
        "total": 1,
        "confidence": 0.9,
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
async def test_chat_contract_url_auth_agent_and_stage_model():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return chat_response(OCR_JSON)

    provider = make_provider(handler)
    try:
        await provider.transcribe_page(IMAGE, page_number=1)
    finally:
        await provider.aclose()

    assert captured["path"] == "/v1/chat/completions"
    assert captured["headers"]["authorization"] == "Bearer test-gateway-token"
    assert captured["headers"]["x-openclaw-model"] == OCR_MODEL
    body = captured["body"]
    # The OpenAI model field is the agent target, not the backend model.
    assert body["model"] == "openclaw/checkr-worker"
    assert body["temperature"] == 0
    assert body["stream"] is False


async def test_ocr_sends_exactly_one_image_data_url():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return chat_response(OCR_JSON)

    provider = make_provider(handler)
    try:
        result = await provider.transcribe_page(IMAGE, page_number=1)
    finally:
        await provider.aclose()

    content = captured["body"]["messages"][1]["content"]
    images = [part for part in content if part.get("type") == "image_url"]
    assert len(images) == 1
    url = images[0]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")
    assert base64.b64decode(url.split(",", 1)[1]) == IMAGE
    assert result.provider == "openclaw"
    assert result.model == OCR_MODEL
    assert result.text == "Q1. SYN SYN-ACK ACK"
    assert result.confidence == pytest.approx(0.9)
    assert result.regions[0]["text"] == "Q1. SYN SYN-ACK ACK"
    assert result.is_mock is False


async def test_evaluation_is_text_only_and_uses_evaluation_model():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        captured["body"] = json.loads(request.content)
        return chat_response(EVAL_JSON)

    provider = make_provider(handler)
    try:
        result = await provider.evaluate_answer(
            evaluation_context(), prompt_version="theory_v2"
        )
    finally:
        await provider.aclose()

    assert captured["headers"]["x-openclaw-model"] == EVAL_MODEL
    content = captured["body"]["messages"][1]["content"]
    assert all(part.get("type") != "image_url" for part in content)
    assert result.provider == "openclaw"
    assert result.model == EVAL_MODEL
    assert result.is_mock is False
    assert len(result.criteria) == 1
    assert result.criteria[0].awarded_marks == 1
    assert result.criteria[0].evidence == ["SYN"]


async def test_extraction_uses_extraction_model_and_strips_fences():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = dict(request.headers)
        return chat_response(f"```json\n{EXTRACT_JSON}\n```")

    provider = make_provider(handler)
    try:
        parsed = await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()

    assert captured["headers"]["x-openclaw-model"] == EXTRACT_MODEL
    assert parsed["exam"]["title"] == "Networks"
    assert parsed["questions"] == []


async def test_content_array_parts_are_concatenated():
    def handler(request: httpx.Request) -> httpx.Response:
        return chat_response(
            [{"type": "text", "text": '{"ok":'}, {"type": "text", "text": " true}"}]
        )

    provider = make_provider(handler)
    try:
        parsed = await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert parsed == {"ok": True}


# --------------------------------------------------------------------------- #
# Configuration and failure modes
# --------------------------------------------------------------------------- #
async def test_missing_api_key_fails_clearly():
    provider = make_provider(lambda request: chat_response(OCR_JSON), api_key="")
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.transcribe_page(IMAGE, page_number=1)
    finally:
        await provider.aclose()
    assert excinfo.value.kind == "config"
    assert "OPENCLAW_API_KEY" in str(excinfo.value)


async def test_production_refuses_openclaw_without_demo_acknowledgement(monkeypatch):
    monkeypatch.setattr(settings, "environment", "production")
    monkeypatch.setattr(settings, "openclaw_demo_only", False)
    with pytest.raises(AIProviderError) as excinfo:
        assert_openclaw_allowed()
    assert excinfo.value.kind == "config"
    assert "OPENCLAW_DEMO_ONLY" in str(excinfo.value)

    monkeypatch.setattr(settings, "openclaw_demo_only", True)
    assert_openclaw_allowed()  # explicit acknowledgement is allowed


async def test_http_500_raises_provider_error_without_mock_fallback():
    provider = make_provider(lambda request: httpx.Response(500, text="boom"))
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert "OpenClaw" in str(excinfo.value)
    assert excinfo.value.retryable is True


async def test_timeout_raises_provider_error_without_mock_fallback():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.TimeoutException("timed out", request=request)

    provider = make_provider(handler)
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert excinfo.value.retryable is True
    assert "timed out" in str(excinfo.value).lower()


async def test_tool_calls_fail_clearly():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {"name": "shell", "arguments": "{}"},
                                }
                            ],
                        }
                    }
                ]
            },
        )

    provider = make_provider(handler)
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert "tool calls" in str(excinfo.value).lower()


async def test_invalid_json_reports_raw_preview():
    raw = "this is not json " * 60

    def handler(request: httpx.Request) -> httpx.Response:
        return chat_response(raw)

    provider = make_provider(handler)
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    message = str(excinfo.value)
    assert "first 500 chars" in message
    assert "this is not json" in message
    assert len(message) < 1200


async def test_empty_content_fails_clearly():
    provider = make_provider(lambda request: chat_response(""))
    try:
        with pytest.raises(AIProviderError) as excinfo:
            await provider.extract_rubric(system="system", user="user")
    finally:
        await provider.aclose()
    assert "empty" in str(excinfo.value).lower()


async def test_health_reports_agent_models_and_gateway_state():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/models"
        assert request.headers["authorization"] == "Bearer test-gateway-token"
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {"id": "openclaw"},
                    {"id": "openclaw/checkr-worker"},
                ],
            },
        )

    provider = make_provider(handler)
    try:
        health = await provider.health()
    finally:
        await provider.aclose()
    assert health["status"] == "connected"
    assert health["agent"] == "checkr-worker"
    assert health["ocr_model"] == OCR_MODEL
    assert health["evaluation_model"] == EVAL_MODEL
    assert health["extraction_model"] == EXTRACT_MODEL
    assert health["is_mock"] is False
