"""평가 요청의 범위와 회귀 통과 조건을 명시한다."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class GoldenSample(BaseModel):
    id: str = Field(min_length=1)
    question: str = Field(min_length=1)
    ground_truth: str = Field(min_length=1)
    question_type: Literal["exact_keyword", "single_hop", "multi_hop"]
    relevant_product_ids: list[str] = Field(min_length=1)
    category: str | None = None
    max_price: int | None = Field(default=None, gt=0)


class DiagnosticThresholds(BaseModel):
    model_config = ConfigDict(extra="forbid")
    context_precision: float = Field(default=0.7, ge=0, le=1)
    context_recall: float = Field(default=0.7, ge=0, le=1)
    faithfulness: float = Field(default=0.8, ge=0, le=1)
    answer_relevancy: float = Field(default=0.7, ge=0, le=1)


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: Literal["vector_only", "hybrid_rerank"] = "vector_only"
    sample_ids: list[str] | None = Field(default=None, min_length=1, max_length=20)
    top_k: int = Field(default=3, ge=1, le=20)
    max_samples: int = Field(default=3, ge=1, le=20)
    thresholds: DiagnosticThresholds = Field(default_factory=DiagnosticThresholds)

    @model_validator(mode="after")
    def validate_selection(self):
        if self.sample_ids is not None:
            if len(set(self.sample_ids)) != len(self.sample_ids):
                raise ValueError("sample_ids에는 중복을 넣을 수 없습니다.")
            if len(self.sample_ids) > self.max_samples:
                raise ValueError("sample_ids 수가 max_samples보다 많습니다.")
        return self


class RegressionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    baseline_run_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    improved_run_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    sample_ids: list[str] | None = Field(default=None, min_length=1, max_length=20)
    top_k: int = Field(default=3, ge=1, le=20)
    max_samples: int = Field(default=3, ge=1, le=20)
    thresholds: DiagnosticThresholds = Field(default_factory=DiagnosticThresholds)
    no_degradation_tolerance: float = Field(default=0.03, ge=0, le=0.2)
    minimum_mean_improvement: float = Field(default=0.01, ge=0, le=1)
    absolute_floor: float = Field(default=0.7, ge=0, le=1)

    @model_validator(mode="after")
    def validate_runs(self):
        if bool(self.baseline_run_id) != bool(self.improved_run_id):
            raise ValueError("저장된 보고서는 baseline/improved run_id를 함께 지정해야 합니다.")
        if self.baseline_run_id and self.sample_ids is not None:
            raise ValueError("run_id 비교 시 sample_ids를 함께 지정할 수 없습니다.")
        if self.sample_ids is not None:
            if len(set(self.sample_ids)) != len(self.sample_ids):
                raise ValueError("sample_ids에는 중복을 넣을 수 없습니다.")
            if len(self.sample_ids) > self.max_samples:
                raise ValueError("sample_ids 수가 max_samples보다 많습니다.")
        return self


class GroundedAnswerOutput(BaseModel):
    answer: str = Field(min_length=1)
    supported_product_ids: list[str] = Field(default_factory=list)
