"""Central configuration loaded from environment variables.

All settings have sensible defaults so the app can boot for inspection even
before every credential is provided. Endpoints that need a missing credential
raise a clear error at request time rather than crashing at import.
"""

from __future__ import annotations

import os
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Optional

from dotenv import load_dotenv
from pydantic import BaseModel, Field

# Load a local .env file if present (no-op in production where real env is set).
load_dotenv()

BASE_DIR = Path(__file__).resolve().parent.parent


_PLACEHOLDER_VALUES = frozenset(
    {"none", "null", "undefined", "not-configured", "not-set", "dummy", ""}
)


def _clean_key(val: Optional[str]) -> Optional[str]:
    """Return a stripped credential, or None for empty/placeholder values.

    Infra templates (e.g. Bicep) set unset secrets to the literal string
    ``none``; those must never be treated as real credentials.
    """
    if not val:
        return None
    cleaned = val.strip()
    if cleaned.lower() in _PLACEHOLDER_VALUES:
        return None
    return cleaned


def _env_key(*names: str) -> Optional[str]:
    """First real (non-placeholder) credential among the given env var names."""
    for name in names:
        cleaned = _clean_key(os.getenv(name))
        if cleaned:
            return cleaned
    return None


def _env_choice(name: str) -> Optional[str]:
    """An explicitly chosen provider name, ignoring placeholder values."""
    cleaned = _clean_key(os.getenv(name))
    return cleaned.lower() if cleaned else None


_OCR_PROVIDER_ALIASES = {
    "nim": "nim",
    "nvidia": "nim",
    "paddle": "nim",
    "paddleocr": "nim",
    "tesseract": "tesseract",
}


def _default_ocr_provider() -> str:
    """``OCR_PROVIDER`` (tesseract | nim); unset -> nim when an NVIDIA key exists."""
    explicit = _env_choice("OCR_PROVIDER")
    if explicit:
        return _OCR_PROVIDER_ALIASES.get(explicit, explicit)
    if _env_key("NVIDIA_API_KEY", "NIM_API_KEY"):
        return "nim"
    return "tesseract"


def _default_llm_provider() -> str:
    explicit = _env_choice("LLM_PROVIDER")
    if explicit:
        return explicit
    if _env_key("NVIDIA_API_KEY", "NIM_API_KEY"):
        return "nim"
    if _env_key("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        return "gemini"
    if _env_key("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        return "anthropic"
    return "gemini"


def _default_llm_model() -> str:
    explicit = os.getenv("LLM_MODEL")
    if explicit:
        return explicit.strip()
    provider = _default_llm_provider()
    if provider in ("anthropic", "claude"):
        return "claude-3-5-sonnet-20241022"
    if provider in ("nim", "nvidia", "nemotron"):
        return "nvidia/nemotron-3.5-super-vl-120b-a12b"
    if provider in ("openai", "openai_compatible"):
        return "gpt-4o-mini"
    return "gemini-2.5-flash"


def _default_embedding_provider() -> str:
    explicit = _env_choice("EMBEDDING_PROVIDER")
    if explicit:
        return explicit
    if _env_key("NVIDIA_API_KEY", "NIM_API_KEY"):
        return "nim"
    return "openai"


def _default_embedding_model() -> str:
    explicit = os.getenv("EMBEDDING_MODEL")
    if explicit:
        return explicit.strip()
    provider = _default_embedding_provider()
    if provider in ("nim", "nvidia", "nemotron"):
        # nemotron-3-embed-1b was retired by NVIDIA on 2026-11-23 (410 Gone).
        return "nvidia/nemotron-3.5-embed-1b"
    return "text-embedding-3-small"


def _default_embedding_dim() -> int:
    explicit = os.getenv("EMBEDDING_DIM")
    if explicit:
        return int(explicit.strip())
    provider = _default_embedding_provider()
    if provider in ("nim", "nvidia", "nemotron"):
        return 2048
    return 1536


def _default_secret_key() -> str:
    key = os.getenv("SECRET_KEY", "").strip()
    if key and key != "chattamai-insecure-dev-secret-change-me":
        return key
    auth_req = os.getenv("AUTH_REQUIRED", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    if auth_req:
        raise RuntimeError(
            "FATAL: SECRET_KEY must be set when AUTH_REQUIRED is enabled."
        )
    return secrets.token_urlsafe(32)


def _default_auth_required() -> bool:
    return os.getenv("AUTH_REQUIRED", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )


class Settings(BaseModel):
    """Runtime configuration for the RAG system."""

    # --- Data / storage locations ---
    kbr_data_dir: Path = Field(
        default_factory=lambda: Path(
            os.getenv("KBR_DATA_DIR", str(BASE_DIR / "data" / "kbr"))
        )
    )
    index_dir: Path = Path(os.getenv("INDEX_DIR", str(BASE_DIR / "data" / "index")))

    # --- Chunking ---
    chunk_size: int = int(os.getenv("CHUNK_SIZE", "1000"))
    chunk_overlap: int = int(os.getenv("CHUNK_OVERLAP", "150"))

    # --- Latency / cost caches (single source of truth; env aliases below) ---
    embedding_cache_ttl: float = float(os.getenv("EMBEDDING_CACHE_TTL", "300"))
    embedding_cache_maxsize: int = int(os.getenv("EMBEDDING_CACHE_MAXSIZE", "1024"))
    embedding_batch_size: int = int(os.getenv("EMBEDDING_BATCH_SIZE", "128"))
    embedding_cache_enabled: bool = os.getenv("EMBEDDING_CACHE_ENABLED", "1") not in (
        "0",
        "false",
    )
    analysis_cache_ttl: float = float(os.getenv("ANALYSIS_CACHE_TTL", "300"))
    analysis_cache_maxsize: int = int(os.getenv("ANALYSIS_CACHE_MAXSIZE", "512"))

    # --- Retrieval ---
    # Rule excerpts shown to the analyst. Retrieval reserves one slot per
    # regulated topic in the plan (up to nine), so fewer than 8 can leave a
    # topic's rule unretrieved; it is then reported as a coverage gap.
    top_k: int = int(os.getenv("TOP_K", "8"))
    # Minimum cosine-similarity for a retrieved rule chunk to be used.
    # Scores are higher=better; 0.0 keeps everything (off).
    min_score: float = float(os.getenv("MIN_SCORE", "0.0"))

    # --- Retrieval strategy (app/rag/retrieval.py) ---
    # "advanced": the facts are split by regulated topic, each topic is
    # retrieved for separately, results are rank-fused, de-duplicated and graded
    # for topic coverage. "simple": one hybrid query, top-k (the old behaviour).
    retrieval_strategy: str = (
        os.getenv("RETRIEVAL_STRATEGY", "advanced").strip().lower() or "advanced"
    )
    # MMR trade-off when filling result slots: 1.0 = relevance only.
    retrieval_mmr_lambda: float = float(os.getenv("RETRIEVAL_MMR_LAMBDA", "0.75"))
    # How deep into each sub-query's ranking candidates are considered.
    retrieval_candidates: int = int(os.getenv("RETRIEVAL_CANDIDATES", "12"))
    # Structure-aware ingest (app/rag/structure.py): chunks follow rule
    # boundaries and carry rule id, heading breadcrumb and page. Off = flat
    # sentence chunks. Changing it requires a rebuild (POST /api/ingest).
    structured_chunking: bool = os.getenv(
        "STRUCTURED_CHUNKING", "1"
    ).strip().lower() not in ("0", "false", "no", "off")

    # --- OCR (image / image-PDF plans; plan.md Phase 3) ---
    # Opt-in feature flag, OFF by default so a box without the Tesseract binary
    # and the Pillow/pytesseract/PyMuPDF deps still boots and serves text/PDF
    # plans unchanged. OCR deps are lazily imported only when this is on; see
    # app/rag/ocr.py. Requires the system `tesseract` binary at runtime.
    ocr_enabled: bool = Field(
        default_factory=lambda: os.getenv("OCR_ENABLED", "").strip().lower()
        in ("1", "true", "yes", "on")
    )
    # Engine: "nim" = PaddleOCR via NVIDIA NIM (app/rag/paddle_ocr.py; needs
    # NVIDIA_API_KEY for the hosted endpoint, no Tesseract binary), "tesseract" =
    # local pytesseract. PADDLEOCR_URL may point at a self-hosted NIM
    # (http://<host>:8000/v1/infer); PADDLEOCR_MAX_B64 caps the inline image
    # payload (hosted default 180000, 0 = unlimited) and larger plans are tiled.
    ocr_provider: str = Field(default_factory=_default_ocr_provider)
    paddleocr_url: str = Field(
        default_factory=lambda: (
            os.getenv("PADDLEOCR_URL", "").strip()
            or "https://ai.api.nvidia.com/v1/cv/baidu/paddleocr"
        )
    )
    paddleocr_timeout: float = Field(
        default_factory=lambda: float(os.getenv("PADDLEOCR_TIMEOUT", "60"))
    )
    paddleocr_max_b64: Optional[int] = Field(
        default_factory=lambda: (
            int(os.getenv("PADDLEOCR_MAX_B64", "").strip())
            if os.getenv("PADDLEOCR_MAX_B64", "").strip()
            else None
        )
    )

    # Upper bound on pages OCR'd for one scanned PDF upload (cost / timeout guard).
    ocr_max_pages: int = Field(
        default_factory=lambda: int(os.getenv("OCR_MAX_PAGES", "").strip() or 30)
    )

    # --- Official KBR amendment sync (app/amendments) ---
    # Background check of official LSGD sources for new/changed rule documents.
    # New documents are staged and wait for an admin to approve them.
    amendment_sync_enabled: bool = Field(
        default_factory=lambda: os.getenv("AMENDMENT_SYNC_ENABLED", "1").strip().lower()
        in ("1", "true", "yes", "on")
    )
    amendment_check_interval_hours: float = Field(
        default_factory=lambda: float(
            os.getenv("AMENDMENT_CHECK_INTERVAL_HOURS", "").strip() or 24
        )
    )
    # Extra official PDF URLs to watch (comma separated; host must be allowlisted).
    amendment_extra_urls: str = Field(
        default_factory=lambda: os.getenv("AMENDMENT_EXTRA_URLS", "").strip()
    )
    # Also list LSGD's "Gazette Notifications" feed to find building-rule
    # notifications that are not in the known-source list (app/amendments/sources.py).
    amendment_discovery_enabled: bool = Field(
        default_factory=lambda: os.getenv("AMENDMENT_DISCOVERY_ENABLED", "1")
        .strip()
        .lower()
        in ("1", "true", "yes", "on")
    )

    # --- Vector store (app/rag/vector_backends.py) ---
    # "faiss" (default): an in-process index saved in INDEX_DIR. "pinecone": a
    # Pinecone serverless index over its REST API; the index is created (cosine,
    # dimension = the embedding dimension) when missing unless
    # PINECONE_CREATE_INDEX is off. Each embedding model / index version gets
    # its own namespace "<PINECONE_NAMESPACE>-v<version>-<fingerprint>".
    vector_store_provider: str = Field(
        default_factory=lambda: _env_choice("VECTOR_STORE_PROVIDER") or "faiss"
    )
    pinecone_api_key: Optional[str] = Field(
        default_factory=lambda: _env_key("PINECONE_API_KEY")
    )
    pinecone_index: str = Field(
        default_factory=lambda: _clean_key(os.getenv("PINECONE_INDEX"))
        or "chattamai-kbr"
    )
    # Optional data-plane host (skips the control-plane lookup), e.g.
    # "chattamai-kbr-abc123.svc.aped-4627-b74a.pinecone.io".
    pinecone_host: Optional[str] = Field(
        default_factory=lambda: _clean_key(os.getenv("PINECONE_HOST"))
    )
    pinecone_namespace: str = Field(
        default_factory=lambda: _clean_key(os.getenv("PINECONE_NAMESPACE")) or "kbr"
    )
    pinecone_cloud: str = Field(
        default_factory=lambda: _clean_key(os.getenv("PINECONE_CLOUD")) or "aws"
    )
    pinecone_region: str = Field(
        default_factory=lambda: _clean_key(os.getenv("PINECONE_REGION")) or "us-east-1"
    )
    pinecone_create_index: bool = Field(
        default_factory=lambda: os.getenv("PINECONE_CREATE_INDEX", "1").strip().lower()
        in ("1", "true", "yes", "on")
    )
    pinecone_timeout: float = Field(
        default_factory=lambda: float(os.getenv("PINECONE_TIMEOUT", "").strip() or 30)
    )

    # --- Embeddings (OpenAI / NVIDIA NIM) ---
    embedding_provider: str = Field(default_factory=_default_embedding_provider)
    openai_api_key: Optional[str] = Field(
        default_factory=lambda: _clean_key(os.getenv("OPENAI_API_KEY"))
    )
    openai_base_url: Optional[str] = os.getenv("OPENAI_BASE_URL")  # optional proxy
    embedding_model: str = Field(default_factory=_default_embedding_model)
    embedding_dim: int = Field(default_factory=_default_embedding_dim)

    # --- LLM (Google Gemini, Anthropic Claude, NVIDIA NIM Nemotron) ---
    llm_provider: str = Field(default_factory=_default_llm_provider)
    gemini_api_key: Optional[str] = Field(
        default_factory=lambda: _env_key("GEMINI_API_KEY", "GOOGLE_API_KEY")
    )
    anthropic_api_key: Optional[str] = Field(
        default_factory=lambda: _env_key("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
    )
    anthropic_base_url: Optional[str] = Field(
        default_factory=lambda: os.getenv("ANTHROPIC_BASE_URL")
    )
    nvidia_api_key: Optional[str] = Field(
        default_factory=lambda: _env_key("NVIDIA_API_KEY", "NIM_API_KEY")
    )
    nvidia_base_url: Optional[str] = Field(
        default_factory=lambda: os.getenv(
            "NVIDIA_BASE_URL",
            os.getenv("NIM_BASE_URL", "https://integrate.api.nvidia.com/v1"),
        )
    )
    llm_model: str = Field(default_factory=_default_llm_model)
    llm_max_tokens: int = int(os.getenv("LLM_MAX_TOKENS", "2048"))
    llm_timeout: float = float(os.getenv("LLM_TIMEOUT", "60"))
    llm_max_retries: int = int(os.getenv("LLM_MAX_RETRIES", "2"))

    # --- Secondary Verifier (Dual-LLM Cross-Checker) ---
    verifier_enabled: bool = Field(
        default_factory=lambda: os.getenv("VERIFIER_ENABLED", "").strip().lower()
        in ("1", "true", "yes", "on")
    )
    verifier_provider: str = Field(
        default_factory=lambda: (
            os.getenv("VERIFIER_PROVIDER", "openai").strip().lower() or "openai"
        )
    )
    verifier_base_url: Optional[str] = Field(
        default_factory=lambda: (
            os.getenv("VERIFIER_BASE_URL", "").strip()
            or os.getenv("OPENAI_BASE_URL", "").strip()
            or None
        )
    )
    verifier_api_key: Optional[str] = Field(
        default_factory=lambda: _env_key("VERIFIER_API_KEY", "OPENAI_API_KEY")
    )
    verifier_model: str = Field(
        default_factory=lambda: (
            os.getenv("VERIFIER_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"
        )
    )
    verifier_temperature: float = Field(
        default_factory=lambda: float(os.getenv("VERIFIER_TEMPERATURE", "0.0"))
    )
    verifier_timeout: float = Field(
        default_factory=lambda: float(os.getenv("VERIFIER_TIMEOUT", "45.0"))
    )
    verifier_max_retries: int = Field(
        default_factory=lambda: int(os.getenv("VERIFIER_MAX_RETRIES", "2"))
    )
    verifier_max_tokens: int = Field(
        default_factory=lambda: int(os.getenv("VERIFIER_MAX_TOKENS", "2048"))
    )
    verifier_strict_mode: bool = Field(
        default_factory=lambda: os.getenv("VERIFIER_STRICT_MODE", "").strip().lower()
        in ("1", "true", "yes", "on")
    )

    # --- Auth (see app/services/dbmodel.py + app/routes/auth.py) ---
    # SECRET_KEY must be overridden in production (ephemeral random secret is generated in dev).
    secret_key: str = Field(default_factory=_default_secret_key)
    auth_algorithm: str = Field(
        default_factory=lambda: os.getenv("AUTH_ALGORITHM", "HS256")
    )
    admin_key: Optional[str] = Field(default_factory=lambda: os.getenv("ADMIN_KEY"))
    # Accounts allowed to change the rule corpus, the index and amendments
    # (comma separated; matched case-insensitively). See require_admin.
    admin_emails: str = Field(
        default_factory=lambda: os.getenv("ADMIN_EMAILS", "").strip()
    )
    # Opt-in protection of mutating/paid routes; OFF by default so the
    # credential-less CI smoke test on /api/health keeps passing.
    auth_required: bool = Field(default_factory=_default_auth_required)

    # --- Auth / DB scaffolding (unused by the RAG app today; see DEVELOPMENT.md §7) ---
    # --- TOTP / 2FA (opt-in per user; TOTP_REQUIRED forces enrolment server-wide) ---
    # See app/routes/auth.py + app/services/totp.py. OFF by default keeps the
    # credential-less smoke test and existing tests green.
    totp_required: bool = os.getenv("TOTP_REQUIRED", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    totp_issuer: str = os.getenv("TOTP_ISSUER", "ChattamAI")
    # Seconds the pre-auth TOTP challenge token (``otp_token``) stays valid.
    otp_challenge_ttl_seconds: int = int(os.getenv("OTP_CHALLENGE_TTL", "300"))
    # Recovery codes issued (once) at enable-time; each is single-use.
    totp_recovery_count: int = int(os.getenv("TOTP_RECOVERY_COUNT", "8"))

    # --- Google OAuth (OpenID Connect / Google Identity Services) ---
    google_client_id: Optional[str] = Field(
        default_factory=lambda: _clean_key(os.getenv("GOOGLE_CLIENT_ID"))
    )
    google_client_secret: Optional[str] = Field(
        default_factory=lambda: _clean_key(os.getenv("GOOGLE_CLIENT_SECRET"))
    )
    google_redirect_uri: Optional[str] = Field(
        default_factory=lambda: os.getenv(
            "GOOGLE_REDIRECT_URI", "http://localhost:5173/login"
        )
    )

    # Informational only: the live engine is built in app/services/database.py,
    # which normalizes this value (postgres:// -> postgresql+psycopg://).
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./chattamai.db")
    session_timeout_seconds: int = int(os.getenv("TIME_OUT", "3600"))

    # --- Security & Rate Limiting ---
    cors_origins: str = os.getenv(
        "CORS_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000",
    )
    rate_limit_per_minute: int = int(os.getenv("RATE_LIMIT_PER_MINUTE", "120"))
    # Number of reverse proxies in front of the app that append to
    # X-Forwarded-For (e.g. 1 for Azure Container Apps ingress, 2 with a
    # Cloudflare Worker in front). 0 = no proxy: X-Forwarded-For is ignored,
    # because a client can forge it. The client IP is the entry this many hops
    # from the right, which only trusted proxies could have written.
    trusted_proxy_count: int = int(os.getenv("TRUSTED_PROXY_COUNT", "0"))

    model_config = {"arbitrary_types_allowed": True}

    def ensure_dirs(self) -> None:
        self.kbr_data_dir.mkdir(parents=True, exist_ok=True)
        self.index_dir.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.ensure_dirs()
    return settings
