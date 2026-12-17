"""Application configuration.

All runtime configuration is sourced from environment variables (see `.env.example`).
Nothing secret is ever hard-coded here — missing secrets fall back to safe,
development-only values and are surfaced by :func:`Settings.warnings`.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent.parent  # backend/

AIProviderName = Literal[
    "mock", "ollama", "gemini", "openai", "anthropic", "local", "openclaw"
]
StorageProviderName = Literal["local", "s3"]
Environment = Literal["development", "production", "test"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(BASE_DIR / ".env", BASE_DIR.parent / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Application ---
    app_name: str = "CheckR"
    environment: Environment = "development"
    debug: bool = True
    api_prefix: str = "/api"
    frontend_origin: str = "http://localhost:5173"
    backend_origin: str = "http://localhost:8000"

    # --- Database ---
    database_url: str = "postgresql+asyncpg://checkr:checkr@localhost:5432/checkr"
    database_url_sync: str = "postgresql+psycopg://checkr:checkr@localhost:5432/checkr"

    # --- Redis ---
    redis_url: str = "redis://localhost:6379/0"

    # --- Auth ---
    jwt_secret: str = "insecure-development-secret-change-me"
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 14

    #: Whether the sign-in screen offers self-service account creation. Off by
    #: default: CheckR is deployed as institution-controlled infrastructure and
    #: accounts are provisioned by an administrator. Only enable open sign-up
    #: when it is a deliberate decision for the deployment.
    self_registration_enabled: bool = False

    # --- AI ---
    # ``mock`` exists only for the automated test suite; it is never selected
    # implicitly and is refused outside ENVIRONMENT=test.
    ai_provider: AIProviderName = "ollama"
    ai_api_key: str = ""
    ai_model: str = ""
    ai_base_url: str = ""
    ai_timeout_seconds: int = 90
    ai_max_retries: int = 2
    ai_confidence_high: float = 0.85
    ai_confidence_medium: float = 0.60

    # --- Ollama (local inference runtime) ---
    ollama_base_url: str = "http://localhost:11434"
    #: Legacy single-model setting. Still honoured as the fallback when either
    #: dedicated model below is empty (older deployments only).
    ollama_model: str = "gemma3:4b"
    #: Vision model that reads scanned/handwritten answer-sheet pages (OCR).
    ollama_ocr_model: str = "qwen3-vl:2b-instruct-q4_K_M"
    #: Text model that grades transcribed answers against the marking scheme.
    ollama_evaluation_model: str = "qwen2.5:1.5b"
    ollama_request_timeout: int = 300
    ollama_max_retries: int = 2
    #: Timeout for the Settings "model check" — a real (tiny) inference request
    #: that also pays the one-off cost of loading the model into memory.
    ollama_probe_timeout: int = 90
    #: How long a verified inference result may be reused by health checks
    #: before Settings runs a fresh one.
    ollama_inference_ttl: int = 60
    #: How long Ollama keeps the model resident between requests. Short enough
    #: to release memory on an 8 GB machine, long enough to avoid reloads while
    #: a batch of pages is processed.
    ollama_keep_alive: str = "10m"
    #: Context window requested for every inference call. 16384 fits a
    #: multi-page OCR/evaluation request while keeping the KV cache bounded.
    ollama_num_ctx: int = 16384
    #: Unload models at stage boundaries (OCR done / evaluation done) so only
    #: one of the two models is ever resident on an 8 GB machine.
    ollama_unload_after_stage: bool = True

    # --- Gemini (Google AI Studio / Gemini API) ---
    gemini_api_key: str = ""
    gemini_model: str = "gemma-4-26b-a4b-it"
    gemini_base_url: str = "https://generativelanguage.googleapis.com"
    gemini_timeout_seconds: int = 120
    gemini_max_retries: int = 4
    gemini_max_concurrency: int = 1
    #: Thinking is enabled by default for Gemma 4. ``minimal`` keeps structured
    #: OCR/extraction cheap; set ``high`` for evaluation if benchmarks justify.
    gemini_thinking_level: str = "minimal"
    #: Optional stage overrides. Empty falls back to ``gemini_model``.
    gemini_ocr_model: str = ""
    gemini_evaluation_model: str = ""
    #: Empty means "use gemini_thinking_level" for evaluation too.
    gemini_evaluation_thinking_level: str = ""

    # --- OpenClaw Gateway (demo integration) ---
    #: OpenAI-compatible Gateway base. Keep the Gateway on loopback/tailnet;
    #: its bearer token is operator-level, not a per-user credential.
    openclaw_base_url: str = "http://127.0.0.1:18789/v1"
    openclaw_api_key: str = ""
    #: Agent target sent as the OpenAI ``model`` (``openclaw/<agent>``).
    openclaw_agent: str = "checkr-worker"
    #: Backend models selected through ``x-openclaw-model`` per stage.
    openclaw_ocr_model: str = "opencode-go/gpt-6-luna"
    openclaw_evaluation_model: str = "opencode-go/gpt-6-luna"
    openclaw_extraction_model: str = "opencode-go/gpt-6-luna"
    openclaw_timeout_seconds: int = 300
    #: Must be explicitly true to run the demo provider in production.
    openclaw_demo_only: bool = False

    # --- Rubric extraction (dedicated model) ---
    #: Optional provider override. Empty means "use AI_PROVIDER". Extraction
    #: must never silently reuse the weaker evaluation model.
    rubric_extraction_provider: str = ""
    #: Dedicated extraction model. Empty falls back to the evaluation model
    #: only with a loud startup warning.
    rubric_extraction_model: str = "qwen3:8b"
    rubric_extraction_timeout: int = 900
    rubric_extraction_num_ctx: int = 16384
    rubric_extraction_num_predict: int = 8192
    rubric_extraction_temperature: float = 0.0
    #: Qwen3 and other thinking models must not spend the output budget on
    #: hidden reasoning when we need strict JSON.
    rubric_extraction_think: bool = False
    #: Unload the extraction model immediately after the job.
    rubric_extraction_keep_alive: str = "0"
    rubric_extraction_prompt_version: str = "rubric_extraction_v2"

    # Capability switches. Both default on; disabling either makes the
    # pipeline report the disabled capability explicitly instead of guessing.
    ocr_enabled: bool = True
    evaluation_enabled: bool = True

    # --- Storage ---
    storage_provider: StorageProviderName = "local"
    storage_path: str = "./storage_data"
    s3_bucket: str = ""
    s3_region: str = ""
    s3_endpoint_url: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""

    # --- Uploads ---
    max_upload_mb: int = 40
    max_submission_pages: int = 80

    # --- Worker ---
    worker_enabled: bool = True
    worker_poll_interval_seconds: float = 2.0
    worker_max_attempts: int = 3

    # --- Institution defaults ---
    #: Legacy/test accounts are attached to this institution on first write.
    #: Provisioned accounts receive an explicit membership instead.
    default_institution_name: str = "CheckR University"
    default_institution_slug: str = "checkr-university"

    # --- AI routing / cost ---
    ai_ocr_provider: str = ""
    ai_ocr_model: str = ""
    ai_evaluation_provider: str = ""
    ai_evaluation_model: str = ""
    #: Comma-separated provider names disabled by the operator.
    ai_provider_kill_switch: str = ""
    ai_monthly_budget_usd: float = 0.0
    ai_exam_budget_usd: float = 0.0
    ai_batch_budget_usd: float = 0.0
    ai_budget_alert_ratio: float = 0.8
    #: USD per million input/output tokens used to estimate spend when the
    #: provider does not return billing usage. Zero means "not configured".
    ai_input_cost_per_million_usd: float = 0.0
    ai_output_cost_per_million_usd: float = 0.0
    #: Days after publication during which a student may request revaluation.
    revaluation_window_days: int = 14

    # ------------------------------------------------------------------ #
    # Derived helpers
    # ------------------------------------------------------------------ #
    @property
    def is_production(self) -> bool:
        return self.environment == "production"

    @property
    def is_testing(self) -> bool:
        return self.environment == "test"

    @property
    def ocr_model(self) -> str:
        """Effective OCR model (dedicated setting, else the legacy OLLAMA_MODEL)."""
        return self.ollama_ocr_model or self.ollama_model

    @property
    def evaluation_model(self) -> str:
        """Effective evaluation model (dedicated setting, else OLLAMA_MODEL)."""
        return self.ollama_evaluation_model or self.ollama_model

    @property
    def gemini_ocr_model_effective(self) -> str:
        return self.gemini_ocr_model or self.gemini_model

    @property
    def gemini_evaluation_model_effective(self) -> str:
        return self.gemini_evaluation_model or self.gemini_model

    @property
    def rubric_extraction_provider_effective(self) -> str:
        """Provider for extraction; empty means the application provider."""
        return self.rubric_extraction_provider or self.ai_provider

    @property
    def rubric_extraction_model_effective(self) -> str:
        """Extraction model; empty falls back to the evaluation model."""
        return self.rubric_extraction_model or self.evaluation_model

    @property
    def storage_root(self) -> Path:
        p = Path(self.storage_path)
        if not p.is_absolute():
            p = (BASE_DIR / p).resolve()
        return p

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @field_validator("ai_confidence_high", "ai_confidence_medium")
    @classmethod
    def _clamp_unit(cls, v: float) -> float:
        return max(0.0, min(1.0, v))

    def warnings(self) -> list[str]:
        """Configuration problems worth surfacing at startup."""
        out: list[str] = []
        secret = self.jwt_secret or ""
        if len(secret) < 32 or "change" in secret.lower() or "insecure" in secret.lower():
            out.append(
                "JWT_SECRET is weak or default. Set a long random value before production."
            )
        if (
            self.is_production
            and self.ai_provider not in ("ollama", "local")
            and not self.ai_api_key
        ):
            out.append(f"AI_PROVIDER={self.ai_provider} but AI_API_KEY is empty.")
        if self.ai_provider == "gemini" and not self.gemini_api_key:
            out.append(
                "AI_PROVIDER=gemini but GEMINI_API_KEY is empty; Gemini calls "
                "will fail."
            )
        if self.ai_provider == "openclaw":
            out.append(
                "OpenClaw demo provider enabled: operator-level token; not for "
                "real student data."
            )
            if self.is_production and not self.openclaw_demo_only:
                out.append(
                    "AI_PROVIDER=openclaw in production requires "
                    "OPENCLAW_DEMO_ONLY=true to acknowledge the demo-only, "
                    "operator-level token."
                )
        if self.ai_provider == "mock" and not self.is_testing:
            out.append(
                "AI_PROVIDER=mock is only allowed in the test suite "
                "(ENVIRONMENT=test). The application will refuse to start the "
                "mock provider for real submissions."
            )
        if self.ai_provider == "ollama" and not self.ocr_model:
            out.append(
                "AI_PROVIDER=ollama but neither OLLAMA_OCR_MODEL nor OLLAMA_MODEL "
                "is set."
            )
        if self.ai_provider == "ollama" and not self.evaluation_model:
            out.append(
                "AI_PROVIDER=ollama but neither OLLAMA_EVALUATION_MODEL nor "
                "OLLAMA_MODEL is set."
            )
        if not self.rubric_extraction_model:
            out.append(
                "RUBRIC_EXTRACTION_MODEL is empty; rubric extraction will fall "
                f"back to the evaluation model ({self.evaluation_model}). Set "
                "RUBRIC_EXTRACTION_MODEL=qwen3:8b for criterion-level extraction."
            )
        if "1.5b" in (self.rubric_extraction_model_effective or "").lower():
            out.append(
                "RUBRIC_EXTRACTION_MODEL is a 1.5B model. Criterion-level rubric "
                "extraction is unreliable at this size; configure "
                "RUBRIC_EXTRACTION_MODEL=qwen3:8b."
            )
        if self.is_production and self.storage_provider == "s3" and not self.s3_bucket:
            out.append("STORAGE_PROVIDER=s3 but S3_BUCKET is empty.")
        if self.is_production and self.debug:
            out.append("DEBUG is true in production; tracebacks will not be returned.")
        return out


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
