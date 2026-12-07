"""Application settings loaded from environment variables via pydantic-settings."""

from functools import lru_cache
from typing import Annotated, Any, Optional

from pydantic import BeforeValidator, field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    DotEnvSettingsSource,
)


class RawDotEnvSettingsSource(DotEnvSettingsSource):
    """Dotenv source that returns raw strings (no JSON decoding).

    pydantic-settings tries to `json.loads` list/dict env values, which breaks
    comma-separated strings like `CORS_ORIGINS=http://a.com,http://b.com`.
    This source skips complex-value decoding so pydantic-core validators can
    parse the raw string instead.
    """

    def prepare_field_value(
        self, field_name: str, field: Any, value: Any, value_is_complex: bool
    ) -> Any:
        return value


def _parse_cors_origins(value: Any) -> list[str]:
    """Parse a comma-separated CORS_ORIGINS env string into a list."""
    if isinstance(value, str):
        return [origin.strip() for origin in value.split(",") if origin.strip()]
    return value


class Settings(BaseSettings):
    """Application configuration, loaded from `.env` by default."""

    APP_NAME: str = "RepoPilot AI"
    ENVIRONMENT: str = "development"
    LOG_LEVEL: str = "INFO"

    DATABASE_URL: str
    DB_POOL_SIZE: int = 5
    DB_MAX_OVERFLOW: int = 5
    DB_USE_PGBOUNCER: bool = False

    GEMINI_API_KEY: str = ""
    GEMINI_CHAT_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_EMBEDDING_MODEL: str = "gemini-embedding-001"
    EMBEDDING_DIM: int = 768

    # --- Groq (Phase 4+) ---
    GROQ_API_KEY: Optional[str] = None
    GROQ_CHAT_MODEL: str = "llama-3.3-70b-versatile"

    GITHUB_TOKEN: str = ""
    GITHUB_WEBHOOK_SECRET: str | None = None
    GITHUB_API_BASE: str = "https://api.github.com"
    GITHUB_CONCURRENCY: int = 10
    PR_REVIEW_MAX_DIFF_CHARS: int = 24000

    # --- OpenAI (Phase 3 embeddings) ---
    OPENAI_API_KEY: str = ""
    OPENAI_EMBEDDING_MODEL: str = "text-embedding-3-small"
    OPENAI_EMBEDDING_DIMENSIONS: int = 768

    CHUNK_MAX_CHARS: int = 2000
    CHUNK_MIN_CHARS: int = 120
    CHUNK_FALLBACK_LINES: int = 60
    CHUNK_FALLBACK_OVERLAP: int = 10

    CORS_ORIGINS: Annotated[list[str], BeforeValidator(_parse_cors_origins)] = [
        "http://localhost:3000"
    ]

    MAX_FILE_SIZE_BYTES: int = 100000
    MAX_FILES_PER_REPO: int = 1500
    MAX_CHUNKS_PER_REPO: int = 400

    # --- Embedding (Phase 3) ---
    EMBED_BATCH_SIZE: int = 25
    EMBED_CONCURRENCY: int = 1
    EMBED_MAX_RETRIES: int = 5
    EMBED_MAX_CHARS: int = 2000
    EMBED_MIN_INTERVAL_SECONDS: float = 1.0
    EMBED_TOKENS_PER_MINUTE: int = 20000

    # --- Search (Phase 3) ---
    SEARCH_VECTOR_K: int = 40
    SEARCH_KEYWORD_K: int = 40
    SEARCH_RRF_K: int = 60

    # --- Reranking (Phase 3) ---
    RERANK_CANDIDATES: int = 30
    RERANK_TOP_N: int = 8
    RERANK_MODEL: str = "ms-marco-MiniLM-L-12-v2"
    FLASHRANK_CACHE_DIR: str = ".flashrank_cache"

    # --- pgvector (Phase 3) ---
    HNSW_EF_SEARCH: int = 100

    # --- Chat (Phase 4) ---
    CHAT_MAX_HISTORY_TURNS: int = 6
    CHAT_MAX_QUESTION_CHARS: int = 2000
    CHAT_CONTEXT_CHAR_BUDGET: int = 24000
    CHAT_TEMPERATURE: float = 0.2

    # --- SSE / ingestion (Phase 4) ---
    SSE_HEARTBEAT_SECONDS: int = 15
    INGEST_MAX_CONCURRENT_JOBS: int = 2

    # --- Redis / ARQ (Phase 4 background jobs) ---
    REDIS_HOST: str = "localhost"
    REDIS_PORT: int = 6379
    REDIS_URL: str = ""

    # --- Diagram (Phase 4) ---
    DIAGRAM_MAX_NODES: int = 20
    DIAGRAM_MAX_EDGES: int = 40

    model_config = {"env_file": ".env", "env_file_encoding": "utf-8"}

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        return (
            init_settings,
            RawDotEnvSettingsSource(settings_cls),
            env_settings,
            file_secret_settings,
        )

    @field_validator("DATABASE_URL")
    @classmethod
    def _validate_database_url(cls, value: str) -> str:
        if not value.startswith("postgresql+asyncpg://"):
            raise ValueError(
                "DATABASE_URL must start with 'postgresql+asyncpg://' "
                f"(got: {value!r})"
            )
        return value

    @field_validator("EMBEDDING_DIM")
    @classmethod
    def _validate_embedding_dim(cls, value: int) -> int:
        expected = 768
        if value != expected:
            raise ValueError(
                f"EMBEDDING_DIM must be {expected} to match sql/001_init.sql "
                f"vector({expected}); got {value}"
            )
        return value


@lru_cache
def get_settings() -> Settings:
    """Return a cached Settings instance."""
    return Settings()
