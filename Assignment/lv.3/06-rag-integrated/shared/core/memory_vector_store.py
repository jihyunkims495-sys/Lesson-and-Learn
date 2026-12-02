from collections.abc import Callable
from typing import Any

from langchain_core.documents import Document
from langchain_core.vectorstores import InMemoryVectorStore

from shared.core.filters import metadata_matches


class MetadataMemoryVectorStore(InMemoryVectorStore):
    """메타데이터 사전 필터와 유사도 임계치 계약을 유지하는 메모리 백엔드."""

    def _select_relevance_score_fn(self) -> Callable[[float], float]:
        # InMemoryVectorStore의 원점수는 이미 코사인 유사도입니다.
        return lambda score: max(0.0, min(1.0, score))

    def _similarity_search_with_score_by_vector(
        self,
        embedding: list[float],
        k: int = 4,
        filter: Any = None,
    ) -> list[tuple[Document, float, list[float]]]:
        predicate = filter
        if isinstance(filter, dict):
            predicate = lambda document: metadata_matches(document.metadata, filter)
        return super()._similarity_search_with_score_by_vector(embedding, k=k, filter=predicate)
