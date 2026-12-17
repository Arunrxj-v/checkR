"""Google Gemini / Gemma provider (``generateContent`` REST).

Uses the public Gemini API with a server-side ``x-goog-api-key`` header (never
a query parameter, so the key cannot leak through URLs or proxy logs).

The configured demo model is ``gemma-4-26b-a4b-it`` (Gemma 4 26B A4B IT, a
Mixture-of-Experts model with ~4B active parameters). Gemma models support
``generateContent`` with image input, JSON mode and ``responseSchema`` as of
the live probe recorded in the implementation report; the code still treats
JSON mode as best-effort and validates/repairs defensively.

Only the in-memory copy sent to the provider is resized/JPEG-encoded. Stored
originals and derivatives are never modified.
"""

from __future__ import annotations

import asyncio
import io
import json
import random
import time
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from pydantic import ValidationError

from app.ai.base import AIProviderError
from app.ai.http_utils import detect_mime, encode_b64, extract_json, map_criteria
from app.ai.schemas import RawEvaluation, RawOCR
from app.ai.types import (
    AnswerEvaluationResult,
    CriterionOutcome,
    EvaluationContext,
    OCRPageResult,
)
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)

_DEFAULT_MODEL = "gemma-4-26b-a4b-it"
_DEFAULT_BASE = "https://generativelanguage.googleapis.com"
#: Long edge of the image copy sent to the model.
TARGET_LONG_EDGE = 1600
JPEG_QUALITY = 85
#: Inline image / request caps (Gemini inline_data is bounded per request).
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_REQUEST_BYTES = 20 * 1024 * 1024
#: Never sleep longer than this for a server-provided Retry-After.
MAX_RETRY_AFTER_SECONDS = 120.0


class GeminiProvider:
    name = "gemini"
    is_mock = False

    def __init__(
        self,
        model: str | None = None,
        *,
        ocr_model: str | None = None,
        evaluation_model: str | None = None,
        timeout: int | None = None,
        max_retries: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        base = model or settings.gemini_model or _DEFAULT_MODEL
        self.ocr_model = ocr_model or settings.gemini_ocr_model or base
        self.evaluation_model = (
            evaluation_model or settings.gemini_evaluation_model or base
        )
        #: Legacy single-model attribute: points at the evaluation model.
        self.model = self.evaluation_model
        self.base_url = (settings.gemini_base_url or _DEFAULT_BASE).rstrip("/")
        self.timeout = int(timeout or settings.gemini_timeout_seconds)
        self.max_retries = (
            int(max_retries) if max_retries is not None else settings.gemini_max_retries
        )
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout),
            headers={"User-Agent": "CheckR/gemini"},
            transport=transport,
        )
        self._semaphore = asyncio.Semaphore(max(1, settings.gemini_max_concurrency))

    # ------------------------------------------------------------------ #
    # Configuration
    # ------------------------------------------------------------------ #
    @staticmethod
    def _require_key() -> str:
        key = (settings.gemini_api_key or "").strip()
        if not key:
            raise AIProviderError(
                "AI_PROVIDER=gemini requires GEMINI_API_KEY to be set.",
                retryable=False,
                kind="config",
            )
        return key

    async def require_available(self) -> None:
        self._require_key()

    def _thinking_level(self, role: str) -> str:
        if role == "evaluation" and settings.gemini_evaluation_thinking_level:
            return settings.gemini_evaluation_thinking_level
        return settings.gemini_thinking_level

    # ------------------------------------------------------------------ #
    # Images
    # ------------------------------------------------------------------ #
    @staticmethod
    def _prepare_image(data: bytes) -> tuple[bytes, str]:
        """Downscale/JPEG-encode an in-memory copy; the stored file is untouched."""
        if not data:
            raise AIProviderError(
                "Empty page image supplied to Gemini.",
                retryable=False,
                kind="config",
            )
        try:
            from PIL import Image

            with Image.open(io.BytesIO(data)) as image:
                image = image.convert("RGB")
                width, height = image.size
                scale = TARGET_LONG_EDGE / max(width, height)
                if scale < 1:
                    image = image.resize(
                        (max(1, round(width * scale)), max(1, round(height * scale))),
                        Image.LANCZOS,
                    )
                out = io.BytesIO()
                image.save(out, format="JPEG", quality=JPEG_QUALITY)
                prepared = out.getvalue()
        except AIProviderError:
            raise
        except Exception:  # noqa: BLE001 - unsupported image: send original bytes
            prepared = data
        if len(prepared) > MAX_IMAGE_BYTES:
            raise AIProviderError(
                f"Page image is {len(prepared) / 1024 / 1024:.1f} MB after "
                f"compression; the Gemini limit is {MAX_IMAGE_BYTES // 1024 // 1024} MB. "
                "Reduce the page resolution.",
                retryable=False,
                kind="payload_too_large",
            )
        return prepared, "image/jpeg" if prepared is not data else detect_mime(data)

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #
    @staticmethod
    def _retry_after_seconds(response: httpx.Response) -> float | None:
        value = (response.headers.get("retry-after") or "").strip()
        if not value:
            return None
        try:
            return max(0.0, min(MAX_RETRY_AFTER_SECONDS, float(value)))
        except ValueError:
            try:
                when = parsedate_to_datetime(value)
            except (TypeError, ValueError):
                return None
            if when is None:
                return None
            import datetime as dt

            now = dt.datetime.now(when.tzinfo or dt.UTC)
            return max(0.0, min(MAX_RETRY_AFTER_SECONDS, (when - now).total_seconds()))
        return None

    async def _post(
        self,
        *,
        model: str,
        body: dict[str, Any],
        target: str,
    ) -> dict[str, Any]:
        key = self._require_key()
        url = f"{self.base_url}/v1beta/models/{model}:generateContent"
        headers = {"x-goog-api-key": key, "Content-Type": "application/json"}
        payload_size = len(json.dumps(body).encode("utf-8"))
        if payload_size > MAX_REQUEST_BYTES:
            raise AIProviderError(
                f"Gemini request is {payload_size / 1024 / 1024:.1f} MB; the cap "
                f"is {MAX_REQUEST_BYTES // 1024 // 1024} MB. Split the page or "
                "reduce the image resolution.",
                retryable=False,
                kind="payload_too_large",
            )

        attempts = max(1, self.max_retries + 1)
        for attempt in range(attempts):
            retries = attempt
            started = time.perf_counter()
            try:
                async with self._semaphore:
                    response = await self._client.post(url, json=body, headers=headers)
            except httpx.TimeoutException as exc:
                raise AIProviderError(
                    f"Gemini request timed out after {self.timeout}s for {model}.",
                    retryable=True,
                    kind="timeout",
                ) from exc
            except httpx.HTTPError as exc:
                raise AIProviderError(
                    f"Gemini network error: {exc}",
                    retryable=True,
                    kind="unavailable",
                ) from exc

            latency_ms = int((time.perf_counter() - started) * 1000)
            if response.status_code == 200:
                data = response.json()
                _log_usage(
                    model=model,
                    target=target,
                    data=data,
                    latency_ms=latency_ms,
                    retries=retries,
                )
                return data

            if response.status_code in (429, 500, 502, 503, 504):
                retry_after = self._retry_after_seconds(response)
                if attempt < attempts - 1:
                    wait = retry_after if retry_after is not None else min(
                        60.0, (2 ** attempt) + random.random()
                    )
                    logger.info(
                        "Gemini %s for %s; retrying in %.1fs (attempt %s/%s).",
                        response.status_code,
                        target,
                        wait,
                        attempt + 1,
                        attempts,
                    )
                    await asyncio.sleep(wait)
                    continue
                kind = "rate_limited" if response.status_code == 429 else "unavailable"
                raise AIProviderError(
                    f"Gemini returned HTTP {response.status_code} after "
                    f"{attempts} attempt(s). The batch should pause and retry "
                    f"later rather than hammer the API.",
                    retryable=True,
                    kind=kind,
                    details={
                        "status_code": response.status_code,
                        "retry_after": retry_after,
                        "attempts": attempts,
                    },
                )

            # 400/401/403/404 and other 4xx are permanent: bad key, unknown
            # model, or an invalid request. Never retry them.
            detail = response.text[:500]
            raise AIProviderError(
                f"Gemini rejected the request (HTTP {response.status_code}): {detail}",
                retryable=False,
                kind=(
                    "model_missing"
                    if response.status_code == 404
                    else "config"
                    if response.status_code in (401, 403)
                    else "bad_response"
                ),
                details={"status_code": response.status_code},
            )
        raise AIProviderError(  # pragma: no cover - loop always returns/raises
            "Gemini request failed.", retryable=True, kind="unavailable"
        )

    # ------------------------------------------------------------------ #
    # One JSON-shaped call with at most one repair attempt
    # ------------------------------------------------------------------ #
    async def _generate_json(
        self,
        *,
        system: str,
        user: str,
        images: list[bytes],
        model: str,
        role: str,
        target: str,
        validate: Any | None = None,
        schema: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any], dict[str, int]]:
        text, usage = await self._request_text(
            system=system,
            user=user,
            images=images,
            model=model,
            role=role,
            target=target,
            schema=schema,
        )
        last_error: Exception | None = None
        for attempt in (1, 2):
            try:
                raw = extract_json(text)
                if validate is not None:
                    validate(raw)
                return raw, usage
            except (AIProviderError, ValidationError) as exc:
                last_error = exc
                if attempt == 2:
                    break
                logger.info(
                    "Gemini output for %s failed validation; attempting one repair.",
                    target,
                )
                text, repair_usage = await self._request_text(
                    system=system,
                    user=(
                        f"{user}\n\nYour previous response was unusable: "
                        f"{str(exc)[:300]}\nReturn ONLY a corrected JSON object "
                        "matching the requested schema."
                    ),
                    images=images,
                    model=model,
                    role=role,
                    target=f"{target}:repair",
                    schema=schema,
                )
                for token_key, value in repair_usage.items():
                    usage[token_key] = usage.get(token_key, 0) + value
        raise AIProviderError(
            f"Gemini returned unusable JSON after one repair attempt: {last_error}. "
            f"Raw response (first 500 chars): {text[:500]!r}",
            retryable=False,
            kind="bad_response",
        )

    async def _request_text(
        self,
        *,
        system: str,
        user: str,
        images: list[bytes],
        model: str,
        role: str,
        target: str,
        schema: dict[str, Any] | None = None,
    ) -> tuple[str, dict[str, int]]:
        parts: list[dict[str, Any]] = [{"text": user}]
        for image in images:
            prepared, mime = self._prepare_image(image)
            parts.append(
                {
                    "inline_data": {
                        "mime_type": mime,
                        "data": encode_b64(prepared),
                    }
                }
            )
        generation_config: dict[str, Any] = {
            "temperature": 0,
            # JSON mode is best-effort across Gemma versions; the prompt and
            # Pydantic validation remain authoritative.
            "responseMimeType": "application/json",
            # Bound runaway output; structured responses are far below this.
            "maxOutputTokens": 8192,
        }
        level = self._thinking_level(role)
        if level:
            generation_config["thinkingConfig"] = {"thinkingLevel": level}
        if schema is not None:
            generation_config["responseSchema"] = schema
        body = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": parts}],
            "generationConfig": generation_config,
        }
        data = await self._post(model=model, body=body, target=target)
        text = _text_of(data)
        if not text.strip():
            finish = _finish_reason(data)
            raise AIProviderError(
                "Gemini response did not contain any text content"
                + (f" (finishReason={finish})." if finish else "."),
                retryable=True,
                kind="bad_response",
            )
        metadata = data.get("usageMetadata") or {}
        usage = {
            "prompt_tokens": int(metadata.get("promptTokenCount") or 0),
            "output_tokens": int(metadata.get("candidatesTokenCount") or 0),
        }
        return text, usage

    # ------------------------------------------------------------------ #
    # Provider capabilities
    # ------------------------------------------------------------------ #
    async def transcribe_page(
        self,
        image_bytes: bytes,
        *,
        page_number: int,
        prompt_version: str = "handwriting_v1",
        previous_context: str | None = None,
    ) -> OCRPageResult:
        import inspect

        from app.prompts.registry import ocr_prompt

        module = ocr_prompt(prompt_version)
        if "previous_context" in inspect.signature(module.build).parameters:
            user = module.build(page_number, previous_context=previous_context)
        else:
            user = module.build(page_number)
        started = time.perf_counter()
        raw, usage = await self._generate_json(
            system=module.SYSTEM,
            user=user,
            images=[image_bytes],  # one page per request
            model=self.ocr_model,
            role="ocr",
            target=f"page {page_number}",
            validate=RawOCR.model_validate,
        )
        duration_ms = int((time.perf_counter() - started) * 1000)
        parsed = RawOCR.model_validate(raw)
        return OCRPageResult(
            text=parsed.text,
            confidence=parsed.confidence,
            regions=[region.model_dump() for region in parsed.regions],
            raw=raw,
            model=self.ocr_model,
            provider=self.name,
            prompt_version=prompt_version,
            is_mock=False,
            detected_answers=[item.model_dump() for item in parsed.detected_answers],
            diagrams=[item.model_dump() for item in parsed.diagrams],
            unreadable_regions=[
                item.model_dump() for item in parsed.unreadable_regions
            ],
            manual_review_required=parsed.manual_review_required,
            duration_ms=duration_ms,
            prompt_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("output_tokens"),
        )

    async def evaluate_answer(
        self, context: EvaluationContext, *, prompt_version: str
    ) -> AnswerEvaluationResult:
        from app.prompts.registry import build_evaluation_prompt

        system, user, version = build_evaluation_prompt(context)
        started = time.perf_counter()
        raw, usage = await self._generate_json(
            system=system,
            user=user,
            images=list(context.images),
            model=self.evaluation_model,
            role="evaluation",
            target=f"answer {context.question_label}",
            validate=RawEvaluation.model_validate,
        )
        duration_ms = int((time.perf_counter() - started) * 1000)
        parsed = RawEvaluation.model_validate(raw)
        criteria = map_criteria(
            [item.model_dump() for item in parsed.criteria],
            context.criteria,
            context.max_marks,
        )
        return AnswerEvaluationResult(
            awarded_marks=parsed.awarded_marks,
            max_marks=context.max_marks,
            confidence=parsed.confidence,
            reasoning=parsed.reasoning,
            criteria=[
                CriterionOutcome(
                    name=item["name"],
                    max_marks=item["max_marks"],
                    awarded_marks=item["awarded_marks"],
                    satisfied=item["satisfied"],
                    comment=item["comment"],
                    evidence=item.get("evidence", []),
                    missing_elements=item.get("missing_elements", []),
                    needs_human_review=bool(item.get("needs_human_review", False)),
                )
                for item in criteria
            ],
            strengths=parsed.strengths,
            gaps=parsed.gaps,
            contradictions=parsed.contradictions,
            flags=parsed.flags,
            raw=raw,
            provider=self.name,
            model=self.evaluation_model,
            prompt_version=version,
            is_mock=False,
            needs_human_review=parsed.needs_human_review,
            duration_ms=duration_ms,
            prompt_tokens=usage.get("prompt_tokens"),
            output_tokens=usage.get("output_tokens"),
        )

    async def extract_rubric(
        self,
        *,
        system: str,
        user: str,
        images: list[bytes] | None = None,
    ) -> dict[str, Any]:
        parsed, _usage = await self._generate_json(
            system=system,
            user=user,
            images=list(images or []),
            model=self.model,
            role="extraction",
            target="rubric extraction",
        )
        return parsed

    async def health(self) -> dict:
        """Verify the key and that the configured models are actually listed."""
        payload: dict[str, Any] = {
            "provider": self.name,
            "provider_display_name": "Google Gemini",
            "model": self.evaluation_model,
            "ocr_model": self.ocr_model,
            "evaluation_model": self.evaluation_model,
            "is_mock": False,
            "base_url": self.base_url,
        }
        try:
            key = self._require_key()
        except AIProviderError as exc:
            payload.update(ok=False, status="unavailable", detail=str(exc))
            return payload
        try:
            response = await self._client.get(
                f"{self.base_url}/v1beta/models",
                headers={"x-goog-api-key": key},
                timeout=min(self.timeout, 10),
            )
        except httpx.HTTPError as exc:
            payload.update(
                ok=False,
                status="unavailable",
                detail=f"Gemini API unreachable at {self.base_url}: {exc}",
            )
            return payload
        if response.status_code >= 400:
            payload.update(
                ok=False,
                status="error",
                detail=(
                    f"Gemini ListModels returned HTTP {response.status_code}. "
                    "Check GEMINI_API_KEY."
                ),
            )
            return payload
        try:
            available = [
                str(item.get("name", "")).removeprefix("models/")
                for item in response.json().get("models", [])
            ]
        except (ValueError, AttributeError, TypeError):
            available = []
        missing = [
            model
            for model in dict.fromkeys((self.ocr_model, self.evaluation_model))
            if model not in available
        ]
        if missing:
            payload.update(
                ok=False,
                status="model_not_installed",
                detail=(
                    f"{', '.join(missing)} not available on this key. "
                    f"Available model IDs: {', '.join(available[:25])}"
                    + (" …" if len(available) > 25 else "")
                ),
            )
            return payload
        payload.update(
            ok=True,
            status="connected",
            detail=(
                f"Gemini API reachable; {self.ocr_model} (OCR) and "
                f"{self.evaluation_model} (evaluation) are listed."
            ),
        )
        return payload

    async def aclose(self) -> None:
        await self._client.aclose()


def _text_of(data: dict[str, Any]) -> str:
    try:
        parts = data["candidates"][0]["content"]["parts"]
    except (KeyError, IndexError, TypeError):
        return ""
    return "".join(str(part.get("text", "")) for part in parts if isinstance(part, dict))


def _finish_reason(data: dict[str, Any]) -> str | None:
    try:
        return data["candidates"][0].get("finishReason")
    except (KeyError, IndexError, TypeError):
        return None


def _log_usage(
    *,
    model: str,
    target: str,
    data: dict[str, Any],
    latency_ms: int,
    retries: int,
) -> None:
    usage = data.get("usageMetadata") or {}
    prompt = usage.get("promptTokenCount")
    output = usage.get("candidatesTokenCount")
    total = usage.get("totalTokenCount")
    # Field names avoid the logging redaction keywords (token/secret/key) so
    # usage counts stay visible; values are counts only, never content.
    logger.info(
        "Gemini call model=%s target=%s prompt=%s output=%s total=%s "
        "latency_ms=%s retries=%s",
        model,
        target,
        prompt,
        output,
        total,
        latency_ms,
        retries,
    )
