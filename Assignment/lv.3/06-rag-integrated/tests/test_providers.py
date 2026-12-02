from types import SimpleNamespace

import pytest
from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.runnables import Runnable
from langchain_core.vectorstores import VectorStore
from langchain_ollama import ChatOllama, OllamaEmbeddings
from langchain_postgres.vectorstores import DistanceStrategy
from pydantic import BaseModel, SecretStr

from shared.core import vector_store
from shared.core.config import Settings
from shared.core.exceptions import ConfigurationError
from shared.core.memory_vector_store import MetadataMemoryVectorStore


class ConstantEmbeddings(Embeddings):
    def embed_documents(self, texts):
        return [[1.0, 0.0, 0.0] for _ in texts]

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]


@pytest.fixture(autouse=True)
def isolate_provider_caches(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    factories = [vector_store.get_llm, vector_store.get_embeddings, vector_store.get_vector_store]
    for factory in factories:
        factory.cache_clear()
    yield
    for factory in factories:
        factory.cache_clear()


@pytest.fixture
def settings(monkeypatch):
    values = SimpleNamespace(
        llm_provider="openai",
        embedding_provider="openai",
        vector_backend="pgvector",
        llm_model="gpt-5-mini",
        reasoning_effort="low",
        embedding_model="text-embedding-3-small",
        ollama_base_url="http://127.0.0.1:11434",
        openai_api_key=SecretStr("unit-test-placeholder-not-a-real-key"),
        database_url=SecretStr("postgresql+psycopg://unit:fake%40password@127.0.0.1:5544/unit"),
    )
    monkeypatch.setattr(vector_store, "get_settings", lambda: values)
    return values


def test_openai_factory_forwards_required_parameters_and_caches_only_getter(monkeypatch, settings):
    calls = []

    def constructor(**kwargs):
        calls.append(kwargs)
        return FakeListChatModel(responses=["unused"])

    monkeypatch.setattr(vector_store, "ChatOpenAI", constructor)
    first = vector_store.get_llm()
    assert isinstance(first, BaseChatModel)
    assert vector_store.get_llm() is first
    fresh_one = vector_store.create_llm()
    fresh_two = vector_store.create_llm()
    assert fresh_one is not fresh_two and fresh_one is not first
    assert len(calls) == 3
    assert calls[0]["model"] == "gpt-5-mini"
    assert calls[0]["reasoning_effort"] == "low"
    assert calls[0]["timeout"] == 120


def test_ollama_is_real_abstract_chat_model_with_same_structured_output_contract(
    monkeypatch, settings
):
    settings.llm_provider = "ollama"
    settings.llm_model = "local-test-model"
    settings.openai_api_key = None

    def forbidden_key_access():
        raise AssertionError("Ollama must not request an OpenAI key")

    monkeypatch.setattr(vector_store, "_api_key", forbidden_key_access)
    model = vector_store.create_llm()
    assert isinstance(model, BaseChatModel) and isinstance(model, ChatOllama)
    assert model.model == "local-test-model"
    assert model.base_url == settings.ollama_base_url
    assert model.temperature == 0

    class StructuredAnswer(BaseModel):
        answer: str

    # Runnable 생성까지만 확인한다. invoke는 실행하지 않아 네트워크를 사용하지 않는다.
    assert isinstance(model.with_structured_output(StructuredAnswer), Runnable)


def test_openai_embeddings_forward_model_and_cache_getter(monkeypatch, settings):
    calls = []

    def constructor(**kwargs):
        calls.append(kwargs)
        return ConstantEmbeddings()

    monkeypatch.setattr(vector_store, "OpenAIEmbeddings", constructor)
    first = vector_store.get_embeddings()
    assert isinstance(first, Embeddings)
    assert vector_store.get_embeddings() is first
    assert vector_store.create_embeddings() is not first
    assert len(calls) == 2
    assert calls[0]["model"] == "text-embedding-3-small"
    assert calls[0]["request_timeout"] == 120


def test_ollama_embeddings_do_not_require_openai_key(monkeypatch, settings):
    settings.embedding_provider = "ollama"
    settings.embedding_model = "local-embedding-test"
    settings.openai_api_key = None

    def forbidden_key_access():
        raise AssertionError("Local embeddings must not request an OpenAI key")

    monkeypatch.setattr(vector_store, "_api_key", forbidden_key_access)
    embeddings = vector_store.create_embeddings()
    assert isinstance(embeddings, Embeddings) and isinstance(embeddings, OllamaEmbeddings)
    assert embeddings.model == "local-embedding-test"
    assert embeddings.base_url == settings.ollama_base_url


def test_pgvector_factory_preserves_cosine_jsonb_and_abstract_type(monkeypatch, settings):
    embedding = ConstantEmbeddings()
    calls = []

    def constructor(**kwargs):
        calls.append(kwargs)
        return MetadataMemoryVectorStore(embedding)

    monkeypatch.setattr(vector_store, "get_embeddings", lambda: embedding)
    monkeypatch.setattr(vector_store, "PGVector", constructor)
    store = vector_store.get_vector_store("unit-collection")
    assert isinstance(store, VectorStore)
    assert vector_store.get_vector_store("unit-collection") is store
    assert len(calls) == 1
    assert calls[0]["collection_name"] == "unit-collection"
    assert calls[0]["distance_strategy"] == DistanceStrategy.COSINE
    assert calls[0]["use_jsonb"] is True
    assert calls[0]["relevance_score_fn"](0.2) == pytest.approx(0.8)


def test_memory_vector_factory_isolates_collections_without_database(monkeypatch, settings):
    settings.vector_backend = "memory"
    monkeypatch.setattr(vector_store, "get_embeddings", ConstantEmbeddings)

    def forbidden_database(**kwargs):
        raise AssertionError("Memory vector storage must not construct a database store")

    monkeypatch.setattr(vector_store, "PGVector", forbidden_database)
    first = vector_store.get_vector_store("first")
    assert isinstance(first, MetadataMemoryVectorStore)
    assert vector_store.get_vector_store("first") is first
    assert vector_store.get_vector_store("second") is not first


def test_environment_variables_select_alternate_providers_without_caller_changes(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "ollama")
    monkeypatch.setenv("EMBEDDING_PROVIDER", "ollama")
    monkeypatch.setenv("VECTOR_BACKEND", "memory")
    monkeypatch.setenv("LLM_MODEL", "local-unit-model")
    monkeypatch.setenv("EMBEDDING_MODEL", "local-unit-embeddings")
    values = Settings(
        _env_file=None,
        openai_api_key=None,
        database_url=SecretStr("postgresql+psycopg://unit:unused@127.0.0.1:5544/unit"),
    )
    monkeypatch.setattr(vector_store, "get_settings", lambda: values)
    monkeypatch.setattr(vector_store, "get_embeddings", ConstantEmbeddings)
    assert isinstance(vector_store.create_llm(), ChatOllama)
    assert isinstance(vector_store.create_embeddings(), OllamaEmbeddings)
    assert isinstance(vector_store.get_vector_store("env-selected"), MetadataMemoryVectorStore)


@pytest.mark.parametrize(
    ("field", "function", "arguments"),
    [
        ("llm_provider", vector_store.create_llm, ()),
        ("embedding_provider", vector_store.create_embeddings, ()),
        ("vector_backend", vector_store.get_vector_store, ("unknown",)),
    ],
)
def test_unsupported_provider_configuration_fails_before_network(
    settings, field, function, arguments
):
    setattr(settings, field, "unsupported-unit-test-provider")
    with pytest.raises(ConfigurationError) as error:
        function(*arguments)
    assert error.value.code == "CONFIGURATION_ERROR"
    assert error.value.status_code == 503


@pytest.mark.parametrize("key", [None, "", "   "])
def test_openai_key_is_required_before_constructing_client(monkeypatch, settings, key):
    settings.openai_api_key = None if key is None else SecretStr(key)

    def forbidden_constructor(**kwargs):
        raise AssertionError("No client should be constructed for a missing key")

    monkeypatch.setattr(vector_store, "ChatOpenAI", forbidden_constructor)
    with pytest.raises(ConfigurationError):
        vector_store.create_llm()


def test_raw_connection_normalizes_sqlalchemy_driver_url_without_changing_options(
    monkeypatch, settings
):
    calls = []
    sentinel = object()

    def connect(connection, **kwargs):
        calls.append((connection, kwargs))
        return sentinel

    monkeypatch.setattr(vector_store.psycopg, "connect", connect)
    assert vector_store.get_raw_db_connection() is sentinel
    assert calls[0][0].startswith("postgresql://")
    assert "+psycopg" not in calls[0][0]
    assert "%40" in calls[0][0]
    assert calls[0][1] == {"connect_timeout": 10, "autocommit": True}
