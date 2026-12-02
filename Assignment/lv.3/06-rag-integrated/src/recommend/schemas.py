from typing import Any

from pydantic import AliasChoices, BaseModel, Field, field_validator, model_validator


class KoreanProductMetadata(BaseModel):
    product_id: str
    name: str = Field(validation_alias=AliasChoices("name", "title"))
    title: str = ""
    model_code: str = ""
    category: str
    price: int = Field(ge=0)
    brand: str = ""
    specs: str | dict[str, Any] = Field(default_factory=dict)
    reviews: str | list[Any] = Field(default_factory=list)

    @model_validator(mode="after")
    def preserve_title(self):
        if not self.title:
            self.title = self.name
        return self


class HybridSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    top_k: int = Field(default=5, ge=1, le=30)
    category: str | None = None
    max_price: int | None = Field(default=None, ge=0)
    bm25_weight: float = Field(default=0.6, ge=0, le=1)
    vector_weight: float = Field(default=0.4, ge=0, le=1)

    @model_validator(mode="after")
    def weights_are_nonzero(self):
        if self.bm25_weight + self.vector_weight == 0:
            raise ValueError("검색 가중치 합은 0보다 커야 합니다.")
        return self


class UserActivityLog(BaseModel):
    recent_searches: list[str] = Field(default_factory=list, max_length=30)
    clicked_product_ids: list[str] = Field(default_factory=list, max_length=30)
    budget: int | None = Field(default=None, ge=0)
    preferences: list[str] = Field(default_factory=list, max_length=30)
    min_ram_gb: int | None = Field(default=None, ge=1)
    cpu: str | None = None
    gpu: str | None = None

    @field_validator("preferences", mode="before")
    @classmethod
    def normalize_preferences(cls, value):
        return [value] if isinstance(value, str) else value


class PersonalizedRequest(BaseModel):
    query: str = Field(
        default="활동 이력에 맞는 상품을 추천해주세요.", min_length=1, max_length=2000
    )
    activity_log: UserActivityLog = Field(
        validation_alias=AliasChoices("activity_log", "user_activity", "activity")
    )
    top_k: int = Field(default=3, ge=1, le=10)
    category: str | None = None


class RewrittenQueryOutput(BaseModel):
    keyword_query: str = Field(
        min_length=1, description="모델코드, 브랜드, 핵심 스펙 위주의 키워드"
    )
    semantic_query: str = Field(min_length=1, description="용도와 사용 맥락이 드러나는 자연어 질의")


class QueryRequirements(BaseModel):
    """사용자가 쓴 질의에서 읽은 조건으로, 상품의 실제 사양과 분리한다."""

    min_ram_gb: int | None = Field(default=None, ge=1)
    cpu: str | None = None
    gpu: str | None = None


class RerankedProduct(BaseModel):
    product_id: str
    reason: str = Field(
        min_length=1, description="제공된 활동 이력과 실제 후보 정보에 근거한 추천 사유"
    )


class RerankOutput(BaseModel):
    products: list[RerankedProduct]
