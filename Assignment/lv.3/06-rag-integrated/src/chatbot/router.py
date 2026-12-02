"""규정 챗봇의 세 가지 공개 API."""

from fastapi import APIRouter

from shared.core.schemas import APIResponse
from src.chatbot.schemas import ChunkPreviewRequest, PolicyAskRequest, PolicyIndexRequest
from src.chatbot.service import ask_policy, index_documents, preview_chunks

router = APIRouter(prefix="/v1/chatbot", tags=["사내 규정 챗봇"])


@router.post("/chunks/preview")
def chunk_preview(request: ChunkPreviewRequest):
    return APIResponse.ok(preview_chunks(request))


@router.post("/documents/index")
def document_index(request: PolicyIndexRequest):
    return APIResponse.ok(index_documents(request))


@router.post("/ask")
def ask(request: PolicyAskRequest):
    return APIResponse.ok(ask_policy(request))
