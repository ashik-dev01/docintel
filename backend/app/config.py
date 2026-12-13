"""Central configuration. Every value can be overridden with an environment variable
(or a `.env` file), so the same image runs in dev, CI and production."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="DOCINTEL_", extra="ignore")

    # --- general -----------------------------------------------------------------
    app_name: str = "DocIntel - AI Document Intelligence"
    environment: Literal["dev", "test", "prod"] = "dev"
    log_level: str = "INFO"

    # --- security ----------------------------------------------------------------
    # When set, every /api request must send `X-API-Key: <value>`.
    api_key: str | None = None
    cors_origins: list[str] = ["http://localhost:3000"]
    max_upload_mb: int = 200
    max_files_per_request: int = 50
    max_pdf_pages: int = 3000
    max_spreadsheet_rows: int = 200_000

    # --- storage -----------------------------------------------------------------
    database_url: str = "sqlite:///./data/docintel.db"
    storage_dir: Path = Path("./data/files")

    # --- background processing -----------------------------------------------------
    # "rq"     -> Redis + RQ workers (production, horizontally scalable)
    # "inline" -> in-process thread pool (local dev / tests, no Redis needed)
    queue_backend: Literal["rq", "inline"] = "inline"
    redis_url: str = "redis://localhost:6379/0"
    queue_name: str = "documents"
    job_timeout_seconds: int = 3600
    job_max_retries: int = 2
    inline_workers: int = 2

    # --- OCR ---------------------------------------------------------------------
    ocr_languages: str = "eng"
    ocr_dpi: int = 300
    ocr_workers: int = Field(default=0, description="0 = number of CPU cores")
    # A PDF page with fewer meaningful characters than this is treated as scanned.
    min_text_chars_per_page: int = 25
    low_ocr_confidence: float = 60.0

    # --- AI extraction -------------------------------------------------------------
    # "rules"  -> deterministic parser only (no external calls)
    # "llm"    -> LLM only (falls back to rules if the LLM call fails)
    # "hybrid" -> both, field-level cross-check; disagreements are flagged
    extractor: Literal["rules", "llm", "hybrid"] = "rules"
    llm_provider: Literal["anthropic", "openai"] = "anthropic"
    llm_model: str = "claude-sonnet-5-5"
    llm_api_key: str | None = None
    llm_base_url: str | None = None
    llm_timeout_seconds: float = 60.0
    llm_max_input_chars: int = 24_000
    llm_max_retries: int = 2
    date_order: Literal["DMY", "MDY"] = "DMY"

    # --- validation ----------------------------------------------------------------
    # Rounding tolerance for arithmetic checks: max(absolute, relative x amount).
    # Kept tight on purpose - a 100.00 error on a 26,000 invoice must be caught.
    amount_tolerance: float = 0.05  # absolute currency units (cent rounding across lines)
    amount_tolerance_pct: float = 0.00001  # 0.001 % for very large amounts
    min_field_confidence: float = 0.6

    # --- search ------------------------------------------------------------------
    # "hash"   -> local feature-hashing embeddings (no network; good lexical recall)
    # "openai" -> OpenAI embeddings (true semantic search)
    embedding_provider: Literal["hash", "openai"] = "hash"
    embedding_model: str = "text-embedding-3-small"
    embedding_api_key: str | None = None
    embedding_dim: int = 384
    # Use the pgvector extension (PostgreSQL) for ANN search. When False, vectors are
    # stored as JSON and ranked in-process with NumPy (fine for dev / <100k chunks).
    pgvector: bool = False
    chunk_chars: int = 1200
    chunk_overlap: int = 150


@lru_cache
def get_settings() -> Settings:
    s = Settings()
    s.storage_dir.mkdir(parents=True, exist_ok=True)
    if s.database_url.startswith("sqlite:///"):
        Path(s.database_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    return s
