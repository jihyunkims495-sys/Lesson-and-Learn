from fastapi import APIRouter

from shared.core.schemas import APIResponse
from src.recommend.schemas import HybridSearchRequest, PersonalizedRequest
from src.recommend.service import (
    hybrid_search,
    personalized,
    product_result,
    rerank_by_specs,
    sync_catalog,
)

router = APIRouter(prefix="/v1/recommend", tags=["recommend"])


@router.post("/catalog/sync")
def catalog_sync():
    return APIResponse.ok(sync_catalog())


@router.post("/search/hybrid")
def search_hybrid(request: HybridSearchRequest):
    documents = hybrid_search(
        request.query,
        request.query,
        top_k=max(30, request.top_k * 4),
        category=request.category,
        max_price=request.max_price,
        bm25_weight=request.bm25_weight,
        vector_weight=request.vector_weight,
    )
    documents = rerank_by_specs(documents, request.query)[: request.top_k]
    return APIResponse.ok(
        {"query": request.query, "results": [product_result(doc) for doc in documents]}
    )


@router.post("/personalized")
def recommend_personalized(request: PersonalizedRequest):
    return APIResponse.ok(personalized(request))
