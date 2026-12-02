"""호출부는 LangChain 추상 타입과 DBConnection Protocol에만 의존합니다."""

from functools import lru_cache
from typing import Any, Protocol, Self

import psycopg
from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_core.vectorstores import VectorStore
from langchain_ollama import ChatOllama, OllamaEmbeddings
from langchain_openai import ChatOpenAI, OpenAIEmbeddings
from langchain_postgres import PGVector
from langchain_postgres.vectorstores import DistanceStrategy
from sqlalchemy.engine import make_url

from shared.core.config import get_settings
from shared.core.exceptions import ConfigurationError
from shared.core.memory_vector_store import MetadataMemoryVectorStore


class DBConnection(Protocol):
    def cursor(self, *args: Any, **kwargs: Any) -> Any: ...
    def execute(self, *args: Any, **kwargs: Any) -> Any: ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    def close(self) -> None: ...
    def transaction(self) -> Any: ...
    def __enter__(self) -> Self: ...
    def __exit__(self, *args: object) -> Any: ...


def _api_key() -> str:
    value = get_settings().openai_api_key
    if not value or not value.get_secret_value().strip():
        raise ConfigurationError("OPENAI_API_KEY 환경변수를 설정해주세요.")
    return value.get_secret_value()


def create_llm() -> BaseChatModel:
    """수명이 다른 비동기 평가 작업은 독립 클라이언트를 사용합니다."""
    settings = get_settings()
    if settings.llm_provider == "openai":
        return ChatOpenAI(
            api_key=_api_key(),
            model=settings.llm_model,
            reasoning_effort=settings.reasoning_effort,
            timeout=120,
            max_retries=2,
        )
    if settings.llm_provider == "ollama":
        return ChatOllama(
            model=settings.llm_model,
            base_url=settings.ollama_base_url,
            temperature=0,
            num_ctx=8192,
            client_kwargs={"timeout": 120},
        )
    raise ConfigurationError("지원하지 않는 LLM 제공자입니다.")


@lru_cache
def get_llm() -> BaseChatModel:
    return create_llm()


def create_embeddings() -> Embeddings:
    settings = get_settings()
    if settings.embedding_provider == "openai":
        return OpenAIEmbeddings(
            api_key=_api_key(),
            model=settings.embedding_model,
            request_timeout=120,
            max_retries=2,
        )
    if settings.embedding_provider == "ollama":
        return OllamaEmbeddings(model=settings.embedding_model, base_url=settings.ollama_base_url)
    raise ConfigurationError("지원하지 않는 임베딩 제공자입니다.")


@lru_cache
def get_embeddings() -> Embeddings:
    return create_embeddings()


@lru_cache
def get_vector_store(collection_name: str) -> VectorStore:
    settings = get_settings()
    if settings.vector_backend == "pgvector":
        return PGVector(
            embeddings=get_embeddings(),
            collection_name=collection_name,
            connection=settings.database_url.get_secret_value(),
            distance_strategy=DistanceStrategy.COSINE,
            use_jsonb=True,
            relevance_score_fn=lambda distance: max(0.0, min(1.0, 1.0 - distance)),
        )
    if settings.vector_backend == "memory":
        return MetadataMemoryVectorStore(get_embeddings())
    raise ConfigurationError("지원하지 않는 벡터 스토어입니다.")


def get_raw_db_connection() -> DBConnection:
    url = make_url(get_settings().database_url.get_secret_value())
    return psycopg.connect(
        url.set(drivername="postgresql").render_as_string(hide_password=False),
        connect_timeout=10,
        autocommit=True,
    )
