"""컬렉션에 한정한 메타데이터 조회와 세션 advisory lock을 제공합니다."""

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
from threading import RLock
from typing import Any, Protocol, runtime_checkable

from langchain_core.documents import Document
from psycopg import sql
from psycopg.types.json import Jsonb

from shared.core.config import get_settings
from shared.core.exceptions import ConfigurationError
from shared.core.filters import metadata_matches
from shared.core.memory_vector_store import MetadataMemoryVectorStore
from shared.core.vector_store import get_embeddings, get_raw_db_connection, get_vector_store


@runtime_checkable
class DocumentRepository(Protocol):
    def write_lock(self) -> AbstractContextManager[None]: ...
    def list_documents(self, metadata_filter=None) -> list[Document]: ...
    def upsert_documents(self, documents: list[Document], ids: list[str]) -> None: ...
    def delete_documents(self, ids: list[str]) -> None: ...
    def replace_documents(
        self, documents: list[Document], ids: list[str], stale_ids: list[str]
    ) -> None: ...
    def search(
        self, query: str, k: int = 5, metadata_filter=None
    ) -> list[tuple[Document, float]]: ...


def _validate_ids(documents: list[Document], ids: list[str], stale_ids: list[str]) -> None:
    if len(documents) != len(ids) or len(set(ids)) != len(ids):
        raise ValueError("Document IDs must be unique and match the document count")
    if set(ids) & set(stale_ids):
        raise ValueError("Updated IDs must not also be deleted")


class Repository:
    def __init__(self, collection: str):
        self.collection = collection
        self._namespace = sha256(collection.encode("utf-8")).hexdigest() + ":"

    def _physical_id(self, document_id: str) -> str:
        # PGVector의 PK는 컬렉션 전체에서 고유하므로 물리 ID만 이름 공간을 붙입니다.
        return self._namespace + document_id

    def _logical_id(self, document_id: str) -> str:
        return document_id.removeprefix(self._namespace)

    @contextmanager
    def write_lock(self):
        # 프로세스/워커 사이에서도 조회→임베딩→적재 구간의 중복을 방지합니다.
        with get_raw_db_connection() as connection:
            connection.execute(
                "SELECT pg_advisory_lock(hashtextextended(%s, 0))", (self.collection,)
            )
            try:
                yield
            finally:
                connection.execute(
                    "SELECT pg_advisory_unlock(hashtextextended(%s, 0))", (self.collection,)
                )

    def list_documents(self, metadata_filter: dict[str, Any] | None = None) -> list[Document]:
        clauses = [sql.SQL("c.name = %s")]
        params: list[Any] = [self.collection]

        def compile_filter(filters):
            parts = []
            for key, value in filters.items():
                if key == "$and":
                    parts.extend(compile_filter(child) for child in value)
                    continue
                if isinstance(value, dict) and set(value) == {"$lte"}:
                    if not isinstance(value["$lte"], (int, float)):
                        raise ValueError("Numeric filter required")
                    parts.append(sql.SQL("(e.cmetadata ->> %s)::numeric <= %s"))
                    params.extend([key, value["$lte"]])
                    continue
                if isinstance(value, dict):
                    if set(value) != {"$eq"}:
                        raise ValueError("Unsupported metadata filter")
                    value = value["$eq"]
                parts.append(sql.SQL("e.cmetadata @> %s::jsonb"))
                params.append(Jsonb({key: value}))
            return sql.SQL("({})").format(sql.SQL(" AND ").join(parts))

        if metadata_filter:
            clauses.append(compile_filter(metadata_filter))
        query = sql.SQL(
            "SELECT e.id, e.document, e.cmetadata FROM langchain_pg_embedding e "
            "JOIN langchain_pg_collection c ON c.uuid=e.collection_id WHERE {} ORDER BY e.id"
        ).format(sql.SQL(" AND ").join(clauses))
        with get_raw_db_connection() as connection:
            rows = connection.execute(query, params).fetchall()
        return [
            Document(id=self._logical_id(str(row[0])), page_content=row[1], metadata=row[2])
            for row in rows
        ]

    def upsert_documents(self, documents: list[Document], ids: list[str]) -> None:
        if documents:
            self.replace_documents(documents, ids, [])

    def delete_documents(self, ids: list[str]) -> None:
        if ids:
            self.replace_documents([], [], ids)

    def replace_documents(
        self, documents: list[Document], ids: list[str], stale_ids: list[str]
    ) -> None:
        """변경 청크와 이전 청크를 하나의 DB 트랜잭션에서 교체합니다."""
        _validate_ids(documents, ids, stale_ids)
        if not documents and not stale_ids:
            return
        get_vector_store(self.collection)  # 컬렉션과 테이블 초기화, 임베딩 호출 없음
        vectors = (
            get_embeddings().embed_documents([doc.page_content for doc in documents])
            if documents
            else []
        )
        if len(vectors) != len(documents):
            raise ValueError("Embedding count does not match document count")
        # 외부 임베딩 요청은 트랜잭션 전에 완료합니다. 읽기 요청은 커밋 전까지 이전 버전을 봅니다.
        with get_raw_db_connection() as connection, connection.transaction():
            row = connection.execute(
                "SELECT uuid FROM langchain_pg_collection WHERE name=%s", (self.collection,)
            ).fetchone()
            if row is None:
                raise ConfigurationError("벡터 컬렉션이 초기화되지 않았습니다.")
            collection_id = row[0]
            for document, document_id, vector in zip(documents, ids, vectors, strict=True):
                vector_text = "[" + ",".join(str(float(value)) for value in vector) + "]"
                result = connection.execute(
                    "INSERT INTO langchain_pg_embedding (id,collection_id,embedding,document,cmetadata) "
                    "VALUES (%s,%s,%s::vector,%s,%s) ON CONFLICT (id) DO UPDATE SET "
                    "embedding=EXCLUDED.embedding,document=EXCLUDED.document,cmetadata=EXCLUDED.cmetadata "
                    "WHERE langchain_pg_embedding.collection_id=EXCLUDED.collection_id",
                    (
                        self._physical_id(document_id),
                        collection_id,
                        vector_text,
                        document.page_content,
                        Jsonb(document.metadata),
                    ),
                )
                if result.rowcount != 1:
                    raise ValueError("Document ID belongs to a different collection")
            # 이전 버전의 접두어 없는 ID도 현재 컬렉션 안에서만 정리합니다.
            # 현재 이름 공간의 ID는 다른 문서의 물리 PK일 수 있으므로 legacy
            # 정리 대상에서 제외하고, 명시된 이전 논리 ID의 물리 행만 삭제합니다.
            legacy_ids = [
                value for value in (*stale_ids, *ids) if not value.startswith(self._namespace)
            ]
            delete_ids = [self._physical_id(value) for value in stale_ids] + legacy_ids
            if delete_ids:
                connection.execute(
                    "DELETE FROM langchain_pg_embedding WHERE collection_id=%s AND id=ANY(%s)",
                    (collection_id, delete_ids),
                )

    def search(self, query: str, k: int = 5, metadata_filter=None) -> list[tuple[Document, float]]:
        results = get_vector_store(self.collection).similarity_search_with_relevance_scores(
            query,
            k=k,
            filter=metadata_filter,
        )
        return [
            (doc.model_copy(update={"id": self._logical_id(doc.id) if doc.id else None}), score)
            for doc, score in results
        ]


class MemoryRepository:
    def __init__(self, collection: str):
        self.collection = collection
        self._lock = RLock()

    @property
    def store(self) -> MetadataMemoryVectorStore:
        store = get_vector_store(self.collection)
        if not isinstance(store, MetadataMemoryVectorStore):
            raise ConfigurationError("메모리 저장소 설정을 확인해주세요.")
        return store

    @contextmanager
    def write_lock(self) -> Iterator[None]:
        with self._lock:
            yield

    def list_documents(self, metadata_filter=None) -> list[Document]:
        with self._lock:
            return [
                Document(id=key, page_content=row["text"], metadata=deepcopy(row["metadata"]))
                for key, row in self.store.store.items()
                if metadata_matches(row["metadata"], metadata_filter)
            ]

    def upsert_documents(self, documents: list[Document], ids: list[str]) -> None:
        self.replace_documents(documents, ids, [])

    def delete_documents(self, ids: list[str]) -> None:
        self.replace_documents([], [], ids)

    def replace_documents(
        self, documents: list[Document], ids: list[str], stale_ids: list[str]
    ) -> None:
        _validate_ids(documents, ids, stale_ids)
        if not documents and not stale_ids:
            return
        vectors = (
            self.store.embeddings.embed_documents([doc.page_content for doc in documents])
            if documents
            else []
        )
        if len(vectors) != len(documents):
            raise ValueError("Embedding count does not match document count")
        entries = {
            document_id: {
                "id": document_id,
                "vector": vector,
                "text": document.page_content,
                "metadata": deepcopy(document.metadata),
            }
            for document, document_id, vector in zip(documents, ids, vectors, strict=True)
        }
        with self._lock:
            next_store = {
                key: value for key, value in self.store.store.items() if key not in stale_ids
            }
            next_store.update(entries)
            self.store.store = next_store

    def search(self, query: str, k: int = 5, metadata_filter=None) -> list[tuple[Document, float]]:
        return self.store.similarity_search_with_relevance_scores(
            query, k=k, filter=metadata_filter
        )


@lru_cache
def get_repository(collection: str) -> DocumentRepository:
    backend = get_settings().vector_backend
    if backend == "pgvector":
        return Repository(collection)
    if backend == "memory":
        return MemoryRepository(collection)
    raise ConfigurationError("지원하지 않는 저장소 백엔드입니다.")
