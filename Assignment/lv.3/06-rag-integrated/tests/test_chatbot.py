"""외부 API 없이 중복 적재, 문서 갱신, 검색 필터와 인용 경계를 검증한다."""

from contextlib import contextmanager
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.documents import Document
from langchain_core.exceptions import OutputParserException
from openai import APIConnectionError
from pydantic import ValidationError

from src.chatbot import service
from src.chatbot.schemas import (
    ChunkPreviewRequest,
    CitedAnswerOutput,
    PolicyAskRequest,
    PolicyIndexRequest,
    PolicyMetadata,
)


class FakeRepository:
    def __init__(self):
        self.documents = {}
        self.upsert_calls = 0
        self.replace_calls = 0
        self.events = []
        self.locked = False
        self.fail_upsert = False
        self.fail_delete = False

    @contextmanager
    def write_lock(self):
        assert not self.locked
        self.locked = True
        try:
            yield
        finally:
            self.locked = False

    def list_documents(self, metadata_filter=None):
        assert self.locked
        self.events.append("fetch")
        doc_id = metadata_filter["doc_id"]["$eq"]
        return [doc for doc in self.documents.values() if doc.metadata["doc_id"] == doc_id]

    def upsert_documents(self, documents, ids):
        assert self.locked
        self.events.append("embed_and_upsert")
        self.upsert_calls += 1
        if self.fail_upsert:
            raise RuntimeError("simulated storage failure")
        self.documents.update(zip(ids, documents, strict=True))

    def delete_documents(self, ids):
        assert self.locked
        self.events.append("delete")
        if self.fail_delete:
            raise RuntimeError("simulated deletion failure")
        for doc_id in ids:
            del self.documents[doc_id]

    def replace_documents(self, documents, ids, stale_ids):
        assert self.locked
        self.replace_calls += 1
        staged = self.documents.copy()
        if documents:
            self.events.append("embed_and_upsert")
            self.upsert_calls += 1
            if self.fail_upsert:
                raise RuntimeError("simulated storage failure")
            staged.update(zip(ids, documents, strict=True))
        if stale_ids:
            self.events.append("delete")
            if self.fail_delete:
                raise RuntimeError("simulated deletion failure")
            for doc_id in stale_ids:
                del staged[doc_id]
        self.documents = staged


@pytest.fixture
def repository(monkeypatch):
    repository = FakeRepository()
    monkeypatch.setattr(
        service, "get_settings", lambda: SimpleNamespace(policy_collection="policies")
    )
    monkeypatch.setattr(service, "get_repository", lambda collection: repository)
    return repository


def index_request(text="연차는 인사 부서의 승인 후 사용할 수 있습니다.", **overrides):
    document = {"doc_id": "leave-01", "title": "연차 규정", "department": "HR", "text": text}
    document.update(overrides)
    return PolicyIndexRequest(documents=[document], chunk_size=80, chunk_overlap=10)


def make_document(number, department="HR"):
    metadata = PolicyMetadata(
        doc_id=f"policy-{number}",
        title=f"규정 {number}",
        department=department,
        chunk_index=0,
        content_hash=f"{number:064x}",
        chunk_id=f"policy-{number}_0_{number:08x}",
    ).model_dump()
    return Document(
        page_content=f"근거 {number}: 연차는 사전에 승인받아야 합니다.", metadata=metadata
    )


def setup_ask(monkeypatch, documents, answer, failure=None):
    captured = {"llm_calls": 0}

    class FakeRetriever:
        def invoke(self, question):
            captured["question"] = question
            return documents

    class FakeVectorStore:
        def as_retriever(self, **kwargs):
            captured.update(kwargs)
            return FakeRetriever()

    class FakeLLM:
        def with_structured_output(self, schema):
            assert schema is CitedAnswerOutput
            return self

        def invoke(self, messages):
            captured["llm_calls"] += 1
            captured["messages"] = messages
            if failure is not None:
                raise failure
            return answer

    monkeypatch.setattr(
        service, "get_settings", lambda: SimpleNamespace(policy_collection="policies")
    )
    monkeypatch.setattr(service, "get_vector_store", lambda collection: FakeVectorStore())
    monkeypatch.setattr(service, "get_llm", lambda: FakeLLM())
    return captured


def test_second_index_skips_embedding_entirely(repository):
    first = service.index_documents(index_request())
    second = service.index_documents(index_request())
    assert first["indexed_chunks"] == 1
    assert second["indexed_chunks"] == 0
    assert second["skipped_chunks"] == 1
    assert repository.upsert_calls == 1
    assert repository.replace_calls == 1
    assert repository.events == ["fetch", "embed_and_upsert", "fetch"]
    only_document = next(iter(repository.documents.values()))
    assert only_document.id == only_document.metadata["chunk_id"]
    assert len(only_document.metadata["content_hash"]) == 64


def test_changed_content_replaces_stale_chunks(repository):
    service.index_documents(index_request("기존 규정입니다. " * 30))
    old_ids = set(repository.documents)
    result = service.index_documents(index_request("변경 규정: 연차는 이틀 전에 승인받습니다."))
    assert result["indexed_chunks"] == 1
    assert result["deleted_chunks"] == len(old_ids)
    assert not old_ids.intersection(repository.documents)
    assert repository.events[-3:] == ["fetch", "embed_and_upsert", "delete"]


def test_metadata_change_updates_same_chunk_id(repository):
    service.index_documents(index_request())
    old_ids = set(repository.documents)
    result = service.index_documents(index_request(title="개정 연차 규정", department="People"))
    assert result["skipped_chunks"] == 0
    assert result["indexed_chunks"] == 1
    assert set(repository.documents) == old_ids
    assert next(iter(repository.documents.values())).metadata["department"] == "People"


def test_failed_upsert_preserves_previous_chunks(repository):
    service.index_documents(index_request())
    before = repository.documents.copy()

    repository.fail_upsert = True
    with pytest.raises(RuntimeError):
        service.index_documents(index_request("변경된 규정 본문입니다."))
    assert repository.documents == before


def test_failed_stale_delete_rolls_back_changed_document_replacement(repository):
    service.index_documents(index_request())
    before = repository.documents.copy()
    repository.fail_delete = True
    with pytest.raises(RuntimeError, match="deletion failure"):
        service.index_documents(index_request("개정 규정: 연차는 이틀 전에 승인받습니다."))
    assert repository.documents == before
    assert repository.replace_calls == 2
    assert all(
        document.page_content != "개정 규정: 연차는 이틀 전에 승인받습니다."
        for document in repository.documents.values()
    )


def test_shortened_document_deletes_stale_tail_without_embedding_unchanged_prefix(repository):
    prefix = "제1조 연차는 인사 부서의 사전 승인을 받은 후 사용합니다."
    suffix = "제2조 정산 신청에는 영수증과 지출 목적을 첨부합니다. " * 12
    service.index_documents(index_request(f"{prefix}\n\n{suffix}"))
    previous_ids = set(repository.documents)
    assert len(previous_ids) > 1
    result = service.index_documents(index_request(prefix))
    assert result["indexed_chunks"] == 0
    assert result["skipped_chunks"] == 1
    assert result["deleted_chunks"] == len(previous_ids) - 1
    assert len(repository.documents) == 1
    assert repository.upsert_calls == 1
    assert repository.replace_calls == 2


def test_preview_compares_chunk_counts():
    text = "연차 신청은 사전 승인이 필요합니다.\n\n" * 30
    result = service.preview_chunks(
        ChunkPreviewRequest(text=text, small_chunk_size=60, large_chunk_size=200, chunk_overlap=10)
    )
    small, large = result["comparisons"]
    assert small["chunk_count"] > large["chunk_count"]
    assert max(sample["length"] for sample in small["samples"]) <= 60


def test_ask_filters_department_and_threshold_and_returns_only_used_source(monkeypatch):
    captured = setup_ask(
        monkeypatch,
        [make_document(1), make_document(2)],
        {"answer": "사전 승인이 필요합니다.[2]", "cited_numbers": [2]},
    )
    result = service.ask_policy(
        PolicyAskRequest(
            question="연차는 어떻게 신청하나요?", department="HR", score_threshold=0.75, top_k=3
        )
    )
    assert captured["search_type"] == "similarity_score_threshold"
    assert captured["search_kwargs"] == {
        "k": 3,
        "score_threshold": 0.75,
        "filter": {"department": {"$eq": "HR"}},
    }
    assert result["cited_numbers"] == [2]
    assert [source["doc_id"] for source in result["sources"]] == ["policy-2"]


@pytest.mark.parametrize(
    "answer",
    [
        {"answer": "승인 없이 사용할 수 있습니다.", "cited_numbers": []},
        {"answer": "승인이 필요합니다.[1]", "cited_numbers": [2]},
        {"answer": "승인이 필요합니다.[99]", "cited_numbers": [99]},
        {"answer": "승인이 필요합니다.[0]", "cited_numbers": [0]},
        {"answer": "승인이 필요합니다.[1]", "cited_numbers": [1, 2]},
    ],
)
def test_invalid_or_uncited_output_abstains(monkeypatch, answer):
    setup_ask(monkeypatch, [make_document(1)], answer)
    result = service.ask_policy(PolicyAskRequest(question="연차 신청 방법"))
    assert result == {"answer": service.ABSTENTION, "cited_numbers": [], "sources": []}


@pytest.mark.parametrize("failure_type", ["validation", "parser"])
def test_structured_parsing_failure_inside_invoke_abstains(monkeypatch, failure_type):
    if failure_type == "validation":
        with pytest.raises(ValidationError) as captured_error:
            CitedAnswerOutput.model_validate({"answer": "출처 목록이 누락된 응답"})
        failure = captured_error.value
    else:
        failure = OutputParserException("invalid structured output")
    captured = setup_ask(monkeypatch, [make_document(1)], None, failure=failure)
    result = service.ask_policy(PolicyAskRequest(question="연차 신청 방법"))
    assert captured["llm_calls"] == 1
    assert result == {"answer": service.ABSTENTION, "cited_numbers": [], "sources": []}


def test_upstream_connection_error_is_not_hidden_as_missing_evidence(monkeypatch):
    failure = APIConnectionError(
        request=httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    )
    setup_ask(monkeypatch, [make_document(1)], None, failure=failure)
    with pytest.raises(APIConnectionError):
        service.ask_policy(PolicyAskRequest(question="연차 신청 방법"))


def test_no_retrieved_evidence_does_not_call_llm(monkeypatch):
    captured = setup_ask(monkeypatch, [], None)
    result = service.ask_policy(PolicyAskRequest(question="근거 없는 질문"))
    assert result["sources"] == []
    assert result["answer"] == service.ABSTENTION
    assert captured["llm_calls"] == 0


def test_defensive_department_check_does_not_expose_wrong_department(monkeypatch):
    captured = setup_ask(monkeypatch, [make_document(1, department="Finance")], None)
    result = service.ask_policy(PolicyAskRequest(question="급여 지급 기준", department="HR"))
    assert result["sources"] == []
    assert captured["llm_calls"] == 0


@pytest.mark.parametrize(
    "factory",
    [
        lambda: ChunkPreviewRequest(small_chunk_size=50, chunk_overlap=50),
        lambda: ChunkPreviewRequest(small_chunk_size=600, large_chunk_size=200),
        lambda: PolicyAskRequest(question="  "),
        lambda: PolicyIndexRequest(
            documents=[index_request().documents[0], index_request().documents[0]]
        ),
        lambda: index_request("  "),
    ],
)
def test_invalid_input_is_rejected(factory):
    with pytest.raises(ValidationError):
        factory()
