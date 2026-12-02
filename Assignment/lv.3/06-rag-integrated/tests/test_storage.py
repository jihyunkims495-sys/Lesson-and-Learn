import copy
import os
from contextlib import ExitStack, nullcontext
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from pydantic import SecretStr
from sqlalchemy.engine import make_url

from shared.core import storage, vector_store
from shared.core.exceptions import ConfigurationError


class ControlledEmbeddings(Embeddings):
    def __init__(self):
        self.failure = False
        self.short_result = False
        self.calls = 0
        self.vectors = {}

    def embed_documents(self, texts):
        self.calls += 1
        if self.failure:
            raise RuntimeError("injected embedding failure")
        if self.short_result:
            return []
        return [self.vectors.get(text, [1.0, 0.0, 0.0]) for text in texts]

    def embed_query(self, text):
        return [1.0, 0.0, 0.0]


@pytest.fixture(autouse=True)
def isolate_repository_caches(monkeypatch):
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    storage.get_repository.cache_clear()
    vector_store.get_vector_store.cache_clear()
    yield
    storage.get_repository.cache_clear()
    vector_store.get_vector_store.cache_clear()


@pytest.fixture
def memory(monkeypatch):
    settings = SimpleNamespace(vector_backend="memory")
    embedding = ControlledEmbeddings()
    monkeypatch.setattr(storage, "get_settings", lambda: settings)
    monkeypatch.setattr(vector_store, "get_settings", lambda: settings)
    monkeypatch.setattr(vector_store, "get_embeddings", lambda: embedding)

    def forbidden_database():
        raise AssertionError("Memory repository must not open a database connection")

    monkeypatch.setattr(storage, "get_raw_db_connection", forbidden_database)
    return embedding


def test_repository_factory_selects_pgvector_adapter_without_connecting(monkeypatch):
    monkeypatch.setattr(storage, "get_settings", lambda: SimpleNamespace(vector_backend="pgvector"))
    repo = storage.get_repository("pg-test")
    assert isinstance(repo, storage.Repository)
    assert storage.get_repository("pg-test") is repo


def test_repository_factory_rejects_unknown_backend(monkeypatch):
    monkeypatch.setattr(storage, "get_settings", lambda: SimpleNamespace(vector_backend="unknown"))
    with pytest.raises(ConfigurationError):
        storage.get_repository("unknown-test")


def test_memory_repository_same_id_overwrite_delete_and_collection_isolation(memory):
    first = storage.get_repository("first")
    second = storage.get_repository("second")
    assert isinstance(first, storage.MemoryRepository)
    assert storage.get_repository("first") is first
    first.upsert_documents([Document(page_content="old", metadata={"version": 1})], ["same"])
    second.upsert_documents([Document(page_content="other collection")], ["same"])
    first.upsert_documents([Document(page_content="new", metadata={"version": 2})], ["same"])
    assert [(doc.id, doc.page_content) for doc in first.list_documents()] == [("same", "new")]
    assert second.list_documents()[0].page_content == "other collection"
    first.delete_documents(["same", "not-present"])
    assert first.list_documents() == []
    assert second.list_documents()[0].id == "same"


def test_metadata_filters_run_before_top_k_for_list_and_cosine_search(memory):
    memory.vectors = {
        "over budget": [1.0, 0.0, 0.0],
        "wrong department": [1.0, 0.0, 0.0],
        "eligible": [0.8, 0.6, 0.0],
        "missing price": [1.0, 0.0, 0.0],
    }
    repo = storage.get_repository("filters")
    docs = [
        Document(page_content="over budget", metadata={"department": "hr", "price": 500}),
        Document(page_content="wrong department", metadata={"department": "dev", "price": 100}),
        Document(page_content="eligible", metadata={"department": "hr", "price": 100}),
        Document(page_content="missing price", metadata={"department": "hr"}),
    ]
    repo.upsert_documents(docs, ["expensive", "dev", "eligible", "missing"])
    conditions = {"$and": [{"department": {"$eq": "hr"}}, {"price": {"$lte": 100}}]}
    assert [doc.id for doc in repo.list_documents(conditions)] == ["eligible"]
    results = repo.search("query", k=1, metadata_filter=conditions)
    assert [(doc.id, score) for doc, score in results] == [("eligible", pytest.approx(0.8))]


def test_memory_threshold_retriever_uses_cosine_relevance_and_department_prefilter(memory):
    memory.vectors = {
        "high": [0.8, 0.6, 0.0],
        "low": [0.6, 0.8, 0.0],
        "opposite": [-1.0, 0.0, 0.0],
        "excluded": [1.0, 0.0, 0.0],
    }
    repo = storage.get_repository("threshold")
    docs = [
        Document(
            page_content=label, metadata={"department": "dev" if label == "excluded" else "hr"}
        )
        for label in memory.vectors
    ]
    repo.upsert_documents(docs, list(memory.vectors))
    store = vector_store.get_vector_store("threshold")
    retriever = store.as_retriever(
        search_type="similarity_score_threshold",
        search_kwargs={"k": 1, "score_threshold": 0.75, "filter": {"department": {"$eq": "hr"}}},
    )
    assert [doc.id for doc in retriever.invoke("query")] == ["high"]
    scores = {doc.id: score for doc, score in repo.search("query", k=4)}
    assert scores["opposite"] == 0.0
    assert scores["high"] == pytest.approx(0.8)


@pytest.mark.parametrize("failure", ["embedding_exception", "wrong_embedding_count"])
def test_atomic_memory_replace_preserves_old_data_on_embedding_failure(memory, failure):
    repo = storage.get_repository("atomic-failure")
    repo.upsert_documents(
        [Document(page_content="old"), Document(page_content="unrelated")], ["old", "keep"]
    )
    before = copy.deepcopy(repo.store.store)
    memory.failure = failure == "embedding_exception"
    memory.short_result = failure == "wrong_embedding_count"
    expected_error = RuntimeError if memory.failure else ValueError
    with pytest.raises(expected_error):
        repo.replace_documents([Document(page_content="new")], ["new"], ["old"])
    assert repo.store.store == before
    assert {doc.id for doc in repo.list_documents()} == {"old", "keep"}


def test_atomic_memory_replace_commits_new_and_removes_only_stale_items(memory):
    repo = storage.get_repository("atomic-success")
    repo.upsert_documents(
        [Document(page_content="old"), Document(page_content="unrelated")], ["old", "keep"]
    )
    repo.replace_documents([Document(page_content="new")], ["new"], ["old"])
    assert {doc.id: doc.page_content for doc in repo.list_documents()} == {
        "new": "new",
        "keep": "unrelated",
    }


@pytest.mark.parametrize(
    ("documents", "ids", "stale"),
    [
        ([Document(page_content="one")], [], []),
        ([Document(page_content="one"), Document(page_content="two")], ["same", "same"], []),
        ([Document(page_content="one")], ["same"], ["same"]),
    ],
)
def test_memory_replace_rejects_invalid_ids_before_embedding(memory, documents, ids, stale):
    repo = storage.get_repository("invalid")
    calls_before = memory.calls
    with pytest.raises(ValueError):
        repo.replace_documents(documents, ids, stale)
    assert memory.calls == calls_before
    assert repo.list_documents() == []


def configure_local_pg(monkeypatch):
    database_url = os.environ.get(
        "TEST_DATABASE_URL", "postgresql+psycopg://rag:rag-local-dev@127.0.0.1:5544/rag"
    )
    if make_url(database_url).host not in {"127.0.0.1", "localhost"}:
        pytest.fail("Database integration tests require an explicit localhost database")
    settings = SimpleNamespace(vector_backend="pgvector", database_url=SecretStr(database_url))
    embedding = ControlledEmbeddings()
    monkeypatch.setattr(storage, "get_settings", lambda: settings)
    monkeypatch.setattr(vector_store, "get_settings", lambda: settings)
    monkeypatch.setattr(storage, "get_embeddings", lambda: embedding)
    monkeypatch.setattr(vector_store, "get_embeddings", lambda: embedding)


class CapturedPgConnection:
    """교체 메서드가 전달하는 INSERT/DELETE의 ID를 작은 로컬 상태로 실행한다."""

    def __init__(self):
        self.rows = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def transaction(self):
        return nullcontext()

    def execute(self, query, parameters=None):
        if query.startswith("SELECT uuid"):
            return SimpleNamespace(fetchone=lambda: ("test-collection",))
        if query.startswith("INSERT INTO"):
            self.rows[parameters[0]] = parameters[3]
            return SimpleNamespace(rowcount=1)
        if query.startswith("DELETE FROM"):
            for document_id in parameters[1]:
                self.rows.pop(document_id, None)
            return SimpleNamespace(rowcount=1)
        raise AssertionError("Unexpected statement in captured PostgreSQL connection")


def captured_pg_repository(monkeypatch):
    connection = CapturedPgConnection()
    monkeypatch.setattr(storage, "get_vector_store", lambda _: object())
    monkeypatch.setattr(storage, "get_embeddings", ControlledEmbeddings)
    monkeypatch.setattr(storage, "get_raw_db_connection", lambda: connection)
    return storage.Repository("captured-id-isolation"), connection


def test_pg_legacy_cleanup_cannot_delete_a_physical_id_used_as_another_logical_id(monkeypatch):
    repo, connection = captured_pg_repository(monkeypatch)
    repo.upsert_documents([Document(page_content="original")], ["original-policy"])
    original_physical_id = next(iter(connection.rows))
    # 별도로 지정한 논리 ID가 기존 행의 물리 ID와 일치하는 경우도 독립성을 유지한다.
    repo.upsert_documents([Document(page_content="separate new document")], [original_physical_id])
    assert connection.rows[original_physical_id] == "original"
    assert set(connection.rows.values()) == {"original", "separate new document"}
    repo.delete_documents([original_physical_id])
    assert connection.rows == {original_physical_id: "original"}


def test_pg_plain_legacy_ids_are_still_migrated_and_deleted(monkeypatch):
    repo, connection = captured_pg_repository(monkeypatch)
    connection.rows["legacy-policy"] = "old unprefixed row"
    repo.upsert_documents([Document(page_content="updated")], ["legacy-policy"])
    assert "legacy-policy" not in connection.rows
    assert list(connection.rows.values()) == ["updated"]
    repo.delete_documents(["legacy-policy"])
    assert connection.rows == {}


@pytest.mark.skipif(
    os.environ.get("RUN_DB_TESTS") != "1",
    reason="Set RUN_DB_TESTS=1 for isolated local PostgreSQL physical-ID collision test",
)
def test_pg_physical_id_reused_as_logical_id_preserves_both_documents(monkeypatch):
    configure_local_pg(monkeypatch)
    collection = f"test_namespace_{uuid4().hex}_ambiguous"
    store = vector_store.get_vector_store(collection)
    repo = storage.get_repository(collection)
    try:
        repo.upsert_documents([Document(page_content="원래 규정")], ["original-policy"])
        with storage.get_raw_db_connection() as connection:
            ambiguous_id = connection.execute(
                "SELECT e.id FROM langchain_pg_embedding e "
                "JOIN langchain_pg_collection c ON c.uuid=e.collection_id WHERE c.name=%s",
                (collection,),
            ).fetchone()[0]
        repo.upsert_documents([Document(page_content="별개의 새로운 규정")], [ambiguous_id])
        assert {doc.id: doc.page_content for doc in repo.list_documents()} == {
            "original-policy": "원래 규정",
            ambiguous_id: "별개의 새로운 규정",
        }
        repo.delete_documents([ambiguous_id])
        assert {doc.id: doc.page_content for doc in repo.list_documents()} == {
            "original-policy": "원래 규정"
        }
    finally:
        store.delete_collection()
        if store._engine is not None:
            store._engine.dispose()


@pytest.mark.skipif(
    os.environ.get("RUN_DB_TESTS") != "1",
    reason="Set RUN_DB_TESTS=1 for isolated local PostgreSQL collection test",
)
def test_pgvector_collections_share_logical_ids_without_cross_updates(monkeypatch):
    """같은 논리 ID를 저장해도 컬렉션별 조회·수정·삭제는 서로 독립적이어야 한다."""
    configure_local_pg(monkeypatch)
    prefix = f"test_namespace_{uuid4().hex}"
    logical_ids = ["shared:policy:0", "공통-문서"]
    with ExitStack() as cleanup:
        repositories = []
        for suffix in ("first", "second"):
            collection = f"{prefix}_{suffix}"
            store = vector_store.get_vector_store(collection)
            if store._engine is not None:
                cleanup.callback(store._engine.dispose)
            cleanup.callback(store.delete_collection)
            repository = storage.get_repository(collection)
            repositories.append(repository)
            documents = [
                Document(
                    page_content=f"{suffix} 컬렉션의 한국어 규정 {index}",
                    metadata={"origin": suffix, "chunk_id": document_id},
                )
                for index, document_id in enumerate(logical_ids)
            ]
            repository.upsert_documents(documents, logical_ids)

        first, second = repositories
        for repository, suffix in zip(repositories, ("first", "second"), strict=True):
            listed = {doc.id: doc for doc in repository.list_documents()}
            assert set(listed) == set(logical_ids)
            assert all(doc.metadata["origin"] == suffix for doc in listed.values())
            assert all(doc.metadata["chunk_id"] == doc.id for doc in listed.values())
            assert all(suffix in doc.page_content for doc in listed.values())
            searched = repository.search("한국어 규정 검색", k=2)
            assert {doc.id for doc, _ in searched} == set(logical_ids)
            assert all(doc.metadata["origin"] == suffix for doc, _ in searched)

        first.upsert_documents(
            [Document(page_content="첫 컬렉션만 수정된 규정", metadata={"origin": "first"})],
            [logical_ids[0]],
        )
        assert {doc.id: doc.page_content for doc in first.list_documents()}[
            logical_ids[0]
        ] == "첫 컬렉션만 수정된 규정"
        assert {doc.id: doc.page_content for doc in second.list_documents()}[
            logical_ids[0]
        ] == "second 컬렉션의 한국어 규정 0"
        first.delete_documents([logical_ids[0]])
        assert {doc.id for doc in first.list_documents()} == {logical_ids[1]}
        assert {doc.id for doc in second.list_documents()} == set(logical_ids)
        assert all(doc.metadata["origin"] == "second" for doc in second.list_documents())


@pytest.mark.skipif(
    os.environ.get("RUN_DB_TESTS") != "1",
    reason="Set RUN_DB_TESTS=1 for isolated local PostgreSQL rollback test",
)
def test_pgvector_replace_rolls_back_insert_when_stale_delete_fails(monkeypatch):
    """실패한 교체의 INSERT가 롤백되는지 고유 테스트 컬렉션에서만 확인한다."""
    configure_local_pg(monkeypatch)
    collection = f"test_atomic_{uuid4().hex}"
    old_id, new_id = f"{collection}_old", f"{collection}_new"
    store = vector_store.get_vector_store(collection)
    repo = storage.get_repository(collection)
    real_connection_factory = storage.get_raw_db_connection

    class DeleteFailureConnection:
        def __init__(self, connection):
            self.connection = connection

        def __enter__(self):
            self.connection.__enter__()
            return self

        def __exit__(self, *args):
            return self.connection.__exit__(*args)

        def transaction(self):
            return self.connection.transaction()

        def execute(self, query, parameters=None):
            if isinstance(query, str) and query.lstrip().startswith(
                "DELETE FROM langchain_pg_embedding"
            ):
                raise RuntimeError("injected stale-delete failure after insert")
            return self.connection.execute(query, parameters)

    try:
        repo.upsert_documents([Document(page_content="old revision")], [old_id])
        with monkeypatch.context() as patch:
            patch.setattr(
                storage,
                "get_raw_db_connection",
                lambda: DeleteFailureConnection(real_connection_factory()),
            )
            with pytest.raises(RuntimeError, match="injected stale-delete failure"):
                repo.replace_documents([Document(page_content="new revision")], [new_id], [old_id])
        assert {doc.id: doc.page_content for doc in repo.list_documents()} == {
            old_id: "old revision"
        }
    finally:
        store.delete_collection()
        if store._engine is not None:
            store._engine.dispose()
