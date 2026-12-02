"""환경 설정: 비밀 값은 프로세스 환경 또는 Git에서 제외한 환경 파일로 받습니다."""

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(PROJECT_ROOT / ".env", PROJECT_ROOT / ".env.local"),
        env_file_encoding="utf-8",
        extra="ignore",
    )
    openai_api_key: SecretStr | None = None
    llm_provider: str = "openai"
    embedding_provider: str = "openai"
    ollama_base_url: str = "http://127.0.0.1:11434"
    vector_backend: str = "pgvector"
    llm_model: str = "gpt-5-mini"
    reasoning_effort: str = "low"
    embedding_model: str = "text-embedding-3-small"
    database_url: SecretStr = SecretStr("postgresql+psycopg://rag:rag-local-dev@127.0.0.1:5544/rag")
    policy_collection: str = "ch4_policies"
    product_collection: str = "ch4_products"
    data_dir: Path = PROJECT_ROOT / "data"
    reports_dir: Path = PROJECT_ROOT / "runtime" / "reports"
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
