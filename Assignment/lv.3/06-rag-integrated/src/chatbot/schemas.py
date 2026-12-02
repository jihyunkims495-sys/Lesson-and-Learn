"""규정 청킹·인덱싱·답변의 입력 계약."""

from pydantic import BaseModel, ConfigDict, Field, model_validator


class PolicyDocumentInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    doc_id: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9가-힣_-]+$")
    title: str = Field(min_length=1, max_length=200)
    department: str = Field(min_length=1, max_length=80)
    text: str = Field(min_length=1, max_length=200_000)


class PolicyMetadata(BaseModel):
    doc_id: str
    title: str
    department: str
    chunk_index: int = Field(ge=0)
    content_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    chunk_id: str


class ChunkPreviewRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    text: str | None = Field(default=None, min_length=1, max_length=200_000)
    small_chunk_size: int = Field(default=200, ge=20, le=4_000)
    large_chunk_size: int = Field(default=600, ge=20, le=8_000)
    chunk_overlap: int = Field(default=40, ge=0, le=1_000)

    @model_validator(mode="after")
    def validate_sizes(self):
        if self.small_chunk_size > self.large_chunk_size:
            raise ValueError("small_chunk_size는 large_chunk_size 이하여야 합니다.")
        if self.chunk_overlap >= self.small_chunk_size:
            raise ValueError("chunk_overlap은 두 청크 크기보다 작아야 합니다.")
        return self


class PolicyIndexRequest(BaseModel):
    documents: list[PolicyDocumentInput] | None = Field(default=None, min_length=1, max_length=100)
    chunk_size: int = Field(default=500, ge=20, le=4_000)
    chunk_overlap: int = Field(default=80, ge=0, le=1_000)

    @model_validator(mode="after")
    def validate_documents_and_sizes(self):
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("chunk_overlap은 chunk_size보다 작아야 합니다.")
        if self.documents is not None:
            doc_ids = [document.doc_id for document in self.documents]
            if len(doc_ids) != len(set(doc_ids)):
                raise ValueError("한 요청에서 doc_id를 중복 사용할 수 없습니다.")
        return self


class PolicyAskRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    question: str = Field(min_length=1, max_length=2_000)
    department: str | None = Field(default=None, min_length=1, max_length=80)
    score_threshold: float = Field(default=0.35, ge=0, le=1)
    top_k: int = Field(default=5, ge=1, le=20)


class CitedAnswerOutput(BaseModel):
    answer: str = Field(
        description="제공된 근거만으로 작성하고 문장에 [1]처럼 출처를 표시한 한국어 답변"
    )
    cited_numbers: list[int] = Field(
        description="답변 본문에서 실제 사용한 출처 번호만 중복 없이 기록"
    )
