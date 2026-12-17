"""Provider factory — the only place that knows which provider is configured.

CheckR's production workflow runs on the local Ollama provider. The ``mock``
provider exists for the test suite only: it must be requested explicitly
(``AI_PROVIDER=mock``) **and** run with ``ENVIRONMENT=test``. Any other
provider name — or mock outside the tests — is a configuration error; it never
degrades into mock results.
"""

from __future__ import annotations

from functools import lru_cache

from app.ai.base import AIProvider, AIProviderError
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger(__name__)


def assert_openclaw_allowed() -> None:
    """Refuse the demo provider in production unless explicitly acknowledged.

    The OpenClaw Gateway token is operator-level, so running it in production
    without a deliberate acknowledgement would be an unsafe default.
    """
    if not settings.is_production:
        return
    if not settings.openclaw_demo_only:
        raise AIProviderError(
            "AI_PROVIDER=openclaw is a demo integration with an operator-level "
            "Gateway token. Set OPENCLAW_DEMO_ONLY=true to acknowledge it, or use "
            "another provider in production.",
            retryable=False,
            kind="config",
        )


def build_provider(name: str | None = None, model: str | None = None) -> AIProvider:
    """Instantiate the configured AI provider.

    Imported lazily so an unused provider never pulls in its HTTP client.
    """
    provider = (name or settings.ai_provider or "ollama").lower()

    if provider == "ollama":
        from app.ai.ollama import OllamaProvider

        return OllamaProvider(model=model) if model else OllamaProvider()

    if provider == "mock":
        # The deterministic mock exists for the test suite only. Real
        # submissions (development or production) must never run on fabricated
        # results, so selecting it outside ENVIRONMENT=test is a hard error.
        if not settings.is_testing:
            raise AIProviderError(
                "AI_PROVIDER=mock is only allowed in the test suite "
                "(ENVIRONMENT=test). Set AI_PROVIDER=ollama to run real local "
                "inference with Ollama.",
                retryable=False,
                kind="config",
            )
        from app.ai.mock import MockProvider

        return MockProvider()

    if provider == "gemini":
        from app.ai.gemini import GeminiProvider

        return GeminiProvider(model=model)

    if provider == "openai":
        from app.ai.openai import OpenAIProvider

        return OpenAIProvider(model=model)

    if provider == "anthropic":
        from app.ai.anthropic import AnthropicProvider

        return AnthropicProvider(model=model)

    if provider == "local":
        from app.ai.local import LocalVisionProvider

        return LocalVisionProvider(model=model) if model else LocalVisionProvider()

    if provider == "openclaw":
        assert_openclaw_allowed()
        from app.ai.openclaw import OpenClawProvider

        return OpenClawProvider(evaluation_model=model) if model else OpenClawProvider()

    # Never fall back to mock: fabricated results are worse than a clear error.
    raise AIProviderError(
        f"Unknown AI provider {provider!r}. Set AI_PROVIDER to one of: "
        "ollama, local, gemini, openai, anthropic, openclaw (mock is for tests only).",
        retryable=False,
        kind="config",
    )


@lru_cache
def get_provider() -> AIProvider:
    """Process-wide provider singleton (holds an HTTP client)."""
    return build_provider()


async def shutdown_provider() -> None:
    shutdown_stage_providers()
    shutdown_extraction_provider()
    try:
        provider = get_provider()
    except Exception:  # pragma: no cover - defensive
        return
    try:
        await provider.aclose()
    finally:
        get_provider.cache_clear()


_stage_cache: dict[tuple[str, str, str | None], AIProvider] = {}


def get_stage_provider(stage: str) -> AIProvider:
    """Provider for ``ocr`` or ``evaluation``, honouring stage overrides.

    When no stage-specific provider/model is configured, the single configured
    provider is returned. This keeps existing deployments and tests unchanged
    while allowing separate frontier models per capability.
    """
    if stage == "ocr":
        name = settings.ai_ocr_provider or settings.ai_provider
        model = settings.ai_ocr_model or None
        configured = bool(settings.ai_ocr_provider or settings.ai_ocr_model)
    else:
        name = settings.ai_evaluation_provider or settings.ai_provider
        model = settings.ai_evaluation_model or None
        configured = bool(settings.ai_evaluation_provider or settings.ai_evaluation_model)

    if not configured:
        return get_provider()

    key = (stage, name, model)
    provider = _stage_cache.get(key)
    if provider is None:
        if name == "ollama":
            from app.ai.ollama import OllamaProvider

            provider = OllamaProvider(
                ocr_model=model if stage == "ocr" else None,
                evaluation_model=model if stage == "evaluation" else None,
            )
        elif name == "openclaw":
            assert_openclaw_allowed()
            from app.ai.openclaw import OpenClawProvider

            provider = OpenClawProvider(
                ocr_model=model if stage == "ocr" else None,
                evaluation_model=model if stage == "evaluation" else None,
            )
        elif name == "gemini":
            from app.ai.gemini import GeminiProvider

            provider = GeminiProvider(
                ocr_model=model if stage == "ocr" else None,
                evaluation_model=model if stage == "evaluation" else None,
            )
        else:
            provider = build_provider(name, model=model)
        _stage_cache[key] = provider
    return provider


def shutdown_stage_providers() -> None:
    _stage_cache.clear()


_extraction_provider: AIProvider | None = None


def get_extraction_provider() -> AIProvider:
    """Provider dedicated to rubric extraction.

    Extraction has its own model because the evaluation model is often a small,
    fast model that cannot produce criterion-level rows. This provider is kept
    separate so changing extraction does not mutate global AI settings or the
    evaluation stage.
    """
    global _extraction_provider
    if _extraction_provider is None:
        name = settings.rubric_extraction_provider_effective
        if name == "openclaw":
            # The OpenClaw backend model comes from OPENCLAW_EXTRACTION_MODEL;
            # RUBRIC_EXTRACTION_MODEL is an Ollama/other-provider setting.
            assert_openclaw_allowed()
            from app.ai.openclaw import OpenClawProvider

            _extraction_provider = OpenClawProvider()
        elif name == "gemini":
            # Extraction uses GEMINI_MODEL; RUBRIC_EXTRACTION_MODEL's default is
            # an Ollama model and would be wrong here.
            from app.ai.gemini import GeminiProvider

            _extraction_provider = GeminiProvider(model=settings.gemini_model)
        elif name == "ollama":
            from app.ai.ollama import OllamaProvider

            model = settings.rubric_extraction_model_effective or None
            _extraction_provider = OllamaProvider(evaluation_model=model)
        else:
            model = settings.rubric_extraction_model_effective or None
            _extraction_provider = build_provider(name, model=model)
    return _extraction_provider


def shutdown_extraction_provider() -> None:
    global _extraction_provider
    _extraction_provider = None
