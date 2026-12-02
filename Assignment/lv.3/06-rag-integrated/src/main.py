import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from shared.core.bootstrap import ensure_sample_data
from shared.core.config import get_settings
from shared.core.exception_handlers import register_exception_handlers
from shared.core.logger import configure_logging
from shared.core.schemas import APIResponse
from shared.core.vector_store import get_vector_store
from src.chatbot.router import router as chatbot_router
from src.evaluations.router import router as evaluation_router
from src.recommend.router import router as recommendation_router

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure_logging()
    logger.info("lifespan startup: preparing sample policy text")
    ensure_sample_data()
    settings = get_settings()
    # 컬렉션 초기화는 임베딩 API를 호출하지 않습니다.
    for collection in (settings.policy_collection, settings.product_collection):
        get_vector_store(collection)
        metadata_format = "JSONB" if settings.vector_backend == "pgvector" else "dict"
        logger.info(
            "lifespan collection ready: %s (backend=%s, cosine, %s)",
            collection,
            settings.vector_backend,
            metadata_format,
        )
    app.state.ready = True
    logger.info("lifespan startup complete")
    yield
    app.state.ready = False
    logger.info("lifespan shutdown complete")


def create_app() -> FastAPI:
    application = FastAPI(
        title="CH4 Integrated RAG API",
        version="0.1.0",
        lifespan=lifespan,
        description="사내 규정 검색, 하이브리드 상품 추천, RAGAS 정량 평가",
    )
    register_exception_handlers(application)
    application.include_router(chatbot_router)
    application.include_router(recommendation_router)
    application.include_router(evaluation_router)

    @application.get("/health", response_model=APIResponse[dict], tags=["health"])
    def health():
        return APIResponse.ok(
            {
                "status": "ready" if getattr(application.state, "ready", False) else "not_started",
                "llm_provider": get_settings().llm_provider,
                "llm_model": get_settings().llm_model,
                "vector_backend": get_settings().vector_backend,
            }
        )

    return application


app = create_app()
