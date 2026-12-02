import asyncio
import copy
import math
from types import SimpleNamespace

import numpy as np
import pytest
from langchain_core.documents import Document
from pydantic import ValidationError

from shared.core.exceptions import SharedException
from src.evaluations import service
from src.evaluations.schemas import GoldenSample, RegressionRequest, RunRequest
from src.evaluations.service import METRIC_NAMES, compare_reports, diagnose, normalize_metric


def report(mode, value, **overrides):
    result = {
        "run_id": "a" * 32 if mode == "vector_only" else "b" * 32,
        "mode": mode,
        "sample_ids": ["exact-1", "single-1", "multi-1"],
        "top_k": 3,
        "dataset_fingerprint": "dataset-a",
        "catalog_fingerprint": "catalog-a",
        "generation_model": "gpt-5-mini",
        "generation_config": {"model": "gpt-5-mini", "reasoning_effort": "low"},
        "generation_config_fingerprint": "generation-low",
        "generation_prompt_fingerprint": "generation-prompt-v1",
        "embedding_model": "text-embedding-3-small",
        "embedding_config": {
            "provider": "openai",
            "model": "text-embedding-3-small",
            "dimensions": None,
        },
        "embedding_config_fingerprint": "embedding-default",
        "retrieval_config": {"vector_backend": "pgvector", "product_collection": "ch4_products"},
        "retrieval_config_fingerprint": "retrieval-pgvector",
        "evaluation_config": {"metrics": list(METRIC_NAMES), "seed": 42},
        "evaluation_config_fingerprint": "evaluation-prompts-v1",
        "ragas_version": "0.4.4",
        "metrics_complete": True,
        "metrics": dict.fromkeys(METRIC_NAMES, value),
    }
    result.update(overrides)
    return result


@pytest.mark.parametrize("value", [None, math.nan, math.inf, -0.1, 1.1, "bad", True])
def test_invalid_measurement_remains_missing(value):
    assert normalize_metric(value) is None


def test_zero_is_a_valid_score_and_not_missing():
    assert normalize_metric(0) == 0.0
    assert normalize_metric("0.75") == 0.75


def test_diagnosis_distinguishes_retrieval_ranking_and_generation():
    metrics = {
        "context_precision": 0.4,
        "context_recall": 0.3,
        "faithfulness": 0.5,
        "answer_relevancy": 0.4,
    }
    types = {item["type"] for item in diagnose(metrics)}
    assert types == {"RETRIEVAL_FAILURE", "LOW_PRECISION", "HALLUCINATION", "ANSWER_IRRELEVANCE"}


def test_missing_measurement_is_not_pass():
    metrics = dict.fromkeys(METRIC_NAMES, 1.0)
    metrics["faithfulness"] = math.nan
    diagnoses = diagnose(metrics)
    assert diagnoses[0]["type"] == "EVALUATION_INCOMPLETE"
    assert all(item["type"] != "PASS" for item in diagnoses)


def test_regression_computes_actual_delta():
    result = compare_reports(
        report("vector_only", 0.6), report("hybrid_rerank", 0.8), RegressionRequest()
    )
    assert result["improvement_delta"]["context_recall"] == pytest.approx(0.2)
    assert result["mean_improvement_delta"] == pytest.approx(0.2)
    assert result["regression_passed"] is True


def test_regression_does_not_hide_a_degraded_metric_in_the_average():
    improved = report("hybrid_rerank", 1.0)
    improved["metrics"]["faithfulness"] = 0.7
    result = compare_reports(report("vector_only", 0.8), improved, RegressionRequest())
    assert result["mean_improvement_delta"] > 0
    assert result["checks"]["no_degradation"] is False
    assert result["regression_passed"] is False


def test_regression_requires_faithfulness_diagnostic_threshold():
    improved = report("hybrid_rerank", 0.9)
    improved["metrics"]["faithfulness"] = 0.75
    result = compare_reports(report("vector_only", 0.7), improved, RegressionRequest())
    assert result["checks"]["no_degradation"] is True
    assert result["checks"]["absolute_floor"] is False
    assert result["regression_passed"] is False
    assert result["thresholds"]["effective_metric_floors"]["faithfulness"] == 0.8
    assert {item["type"] for item in result["diagnoses"]} == {"HALLUCINATION"}


def test_regression_uses_stricter_explicit_absolute_floor():
    result = compare_reports(
        report("vector_only", 0.7),
        report("hybrid_rerank", 0.85),
        RegressionRequest(absolute_floor=0.9),
    )
    assert set(result["thresholds"]["effective_metric_floors"].values()) == {0.9}
    assert result["regression_passed"] is False


def test_regression_rejects_missing_sample_measurements_even_when_means_are_high():
    baseline = report("vector_only", 0.75)
    improved = report("hybrid_rerank", 0.95, metrics_complete=False)
    result = compare_reports(baseline, improved, RegressionRequest())
    assert result["regression_passed"] is False
    assert result["mean_improvement_delta"] is None
    assert {item["type"] for item in result["diagnoses"]} == {"EVALUATION_INCOMPLETE"}


def test_regression_rejects_invalid_metric_with_complete_flag():
    improved = report("hybrid_rerank", 0.95)
    improved["metrics"]["context_recall"] = None
    result = compare_reports(report("vector_only", 0.75), improved, RegressionRequest())
    assert result["improvement_delta"]["context_recall"] is None
    assert result["regression_passed"] is False


@pytest.mark.parametrize(
    "field,value",
    [
        ("sample_ids", ["other"]),
        ("top_k", 5),
        ("catalog_fingerprint", "changed"),
        ("generation_model", "other-model"),
        ("generation_config", {"model": "gpt-5-mini", "reasoning_effort": "high"}),
        ("generation_config_fingerprint", "generation-high"),
        ("generation_prompt_fingerprint", "generation-prompt-v2"),
        ("embedding_config", {"model": "text-embedding-3-small", "dimensions": 512}),
        ("retrieval_config", {"vector_backend": "memory", "product_collection": "ch4_products"}),
        (
            "retrieval_config",
            {"vector_backend": "pgvector", "product_collection": "other_products"},
        ),
        ("retrieval_config_fingerprint", "retrieval-memory"),
        ("evaluation_config", {"metrics": list(METRIC_NAMES), "seed": 123}),
        ("evaluation_config_fingerprint", "evaluation-prompts-v2"),
        ("dataset_fingerprint", "changed"),
    ],
)
def test_regression_requires_comparable_runs(field, value):
    improved = report("hybrid_rerank", 0.9, **{field: value})
    with pytest.raises(SharedException):
        compare_reports(report("vector_only", 0.6), improved, RegressionRequest())


def test_regression_does_not_mutate_stored_reports():
    baseline = report("vector_only", 0.6)
    before = copy.deepcopy(baseline)
    compare_reports(baseline, report("hybrid_rerank", 0.8), RegressionRequest())
    assert baseline == before


@pytest.mark.parametrize(
    "missing_field",
    ["generation_config", "retrieval_config", "generation_prompt_fingerprint", "evaluation_config"],
)
def test_regression_rejects_legacy_report_without_required_settings(missing_field):
    baseline = report("vector_only", 0.6)
    improved = report("hybrid_rerank", 0.8)
    del baseline[missing_field]
    del improved[missing_field]
    with pytest.raises(SharedException):
        compare_reports(baseline, improved, RegressionRequest())


def mock_evaluation_pipeline(monkeypatch):
    sample = GoldenSample(
        id="QA-001",
        question="상품 가격은?",
        ground_truth="1000원이다.",
        question_type="single_hop",
        relevant_product_ids=["product-1"],
    )
    monkeypatch.setattr(service, "_select_samples", lambda request: [sample])
    monkeypatch.setattr(
        service, "_collect_pipeline", lambda samples, request: [{"sample_id": sample.id}]
    )
    monkeypatch.setattr(
        service,
        "_score_with_ragas",
        lambda rows: (
            [dict.fromkeys(METRIC_NAMES, 0.9)],
            "0.4.4",
            {"metrics": list(METRIC_NAMES), "seed": 42},
        ),
    )
    monkeypatch.setattr(service, "_read_json", lambda path: [{"product_id": "product-1"}])
    monkeypatch.setattr(service, "_save_report", lambda report: None)


def test_run_records_nonsecret_model_configuration(monkeypatch, tmp_path):
    mock_evaluation_pipeline(monkeypatch)
    monkeypatch.setattr(
        service, "get_settings", lambda: SimpleNamespace(data_dir=tmp_path, reasoning_effort="high")
    )
    monkeypatch.setattr(service, "get_llm", lambda: SimpleNamespace(model_name="gpt-5-mini"))
    monkeypatch.setattr(
        service,
        "get_embeddings",
        lambda: SimpleNamespace(model="text-embedding-3-small", dimensions=512),
    )
    high = service._run(RunRequest())
    assert high["generation_config"]["reasoning_effort"] == "high"
    assert high["embedding_config"]["provider"] == "openai"
    assert high["embedding_config"]["dimensions"] == 512
    assert len(high["generation_prompt_fingerprint"]) == 64
    assert len(high["evaluation_config_fingerprint"]) == 64
    assert high["retrieval_config"] == {
        "vector_backend": "pgvector",
        "product_collection": "ch4_products",
    }
    assert set(high["generation_config"]) == {
        "provider",
        "model",
        "reasoning_effort",
        "temperature",
        "max_tokens",
        "seed",
    }
    monkeypatch.setattr(
        service, "get_settings", lambda: SimpleNamespace(data_dir=tmp_path, reasoning_effort="low")
    )
    low = service._run(RunRequest())
    assert low["generation_config_fingerprint"] != high["generation_config_fingerprint"]


@pytest.mark.parametrize("reasoning", [None, True, False])
def test_ollama_records_actual_reasoning_without_openai_effort(monkeypatch, tmp_path, reasoning):
    mock_evaluation_pipeline(monkeypatch)
    settings = SimpleNamespace(
        data_dir=tmp_path,
        llm_provider="ollama",
        embedding_provider="ollama",
        reasoning_effort="low",
        vector_backend="memory",
        product_collection="local_products",
    )
    monkeypatch.setattr(service, "get_settings", lambda: settings)
    monkeypatch.setattr(
        service,
        "get_llm",
        lambda: SimpleNamespace(model="qwen3:8b", reasoning=reasoning, num_predict=2048),
    )
    monkeypatch.setattr(service, "get_embeddings", lambda: SimpleNamespace(model="embeddinggemma"))
    result = service._run(RunRequest())
    assert result["generation_config"]["provider"] == "ollama"
    assert result["generation_config"]["reasoning"] is reasoning
    assert result["generation_config"]["max_tokens"] == 2048
    assert "reasoning_effort" not in result["generation_config"]
    assert result["embedding_config"]["provider"] == "ollama"
    assert result["retrieval_config"] == {
        "vector_backend": "memory",
        "product_collection": "local_products",
    }
    settings.reasoning_effort = "high"
    rerun = service._run(RunRequest())
    assert rerun["generation_config_fingerprint"] == result["generation_config_fingerprint"]


def test_ragas_runs_use_independent_llm_and_embedding_clients(monkeypatch):
    import ragas
    import ragas.embeddings
    import ragas.llms

    observed = []
    monkeypatch.setattr(service, "create_llm", object)
    monkeypatch.setattr(service, "create_embeddings", object)

    def cached_client_must_not_be_used():
        raise AssertionError("평가 실행은 캐시된 비동기 클라이언트를 재사용하면 안 됩니다.")

    monkeypatch.setattr(service, "get_llm", cached_client_must_not_be_used)
    monkeypatch.setattr(service, "get_embeddings", cached_client_must_not_be_used)

    def llm_wrapper(client, **kwargs):
        assert kwargs["bypass_temperature"] is True
        assert kwargs["bypass_n"] is True
        return client

    monkeypatch.setattr(ragas.llms, "LangchainLLMWrapper", llm_wrapper)
    monkeypatch.setattr(ragas.embeddings, "LangchainEmbeddingsWrapper", lambda client: client)

    def evaluate_without_network(**kwargs):
        observed.append((kwargs["llm"], kwargs["embeddings"]))
        assert kwargs["raise_exceptions"] is False
        relevancy = next(
            metric for metric in kwargs["metrics"] if metric.name == "answer_relevancy"
        )
        assert relevancy.strictness == 3
        assert relevancy.question_generation.language == "korean"
        return SimpleNamespace(scores=[dict.fromkeys(METRIC_NAMES, 0.9)])

    monkeypatch.setattr(ragas, "evaluate", evaluate_without_network)
    row = {
        "question": "가격은?",
        "answer": "1000원",
        "contexts": ["가격 1000원"],
        "ground_truth": "1000원",
    }
    first = service._score_with_ragas([row])
    second = service._score_with_ragas([row])
    assert observed[0][0] is not observed[1][0]
    assert observed[0][1] is not observed[1][1]
    assert first[2] == second[2]
    assert first[2]["seed"] == 42


def test_korean_question_prompt_is_isolated_and_changes_evaluator_fingerprint():
    service.ensure_ragas_vertexai_compat()
    from ragas.metrics import AnswerRelevancy

    default = AnswerRelevancy().question_generation
    default_instruction = default.instruction
    metrics = service._build_ragas_metrics()
    relevancy = metrics[-1]
    assert relevancy.question_generation is not default
    assert "한국어" in relevancy.question_generation.instruction
    assert "모델코드" in relevancy.question_generation.instruction
    assert default.instruction == default_instruction
    before = service._evaluation_configuration(metrics)
    relevancy.question_generation.instruction += " 변경된 평가 지시입니다."
    after = service._evaluation_configuration(metrics)
    assert service._fingerprint(before) != service._fingerprint(after)
    assert (
        service._build_ragas_metrics()[-1].question_generation.instruction
        == service.RELEVANCY_QUESTION_INSTRUCTION
    )


def test_relevancy_reconstructs_from_answer_only_and_preserves_ragas_formula(monkeypatch):
    relevancy = service._build_ragas_metrics()[-1]
    relevancy.llm = object()
    observed = {}
    answer = "별빛역은 2호선이며 첫차는 오전 5시 30분입니다."
    original_question = "비공개 원질문 표식: 별빛역의 노선과 첫차는?"
    reference = "비공개 정답 표식"

    async def generate_multiple(data, llm, callbacks, n):
        observed["input"] = data.model_dump()
        observed["n"] = n
        observed["prompt"] = relevancy.question_generation.to_string(data)
        return [
            relevancy.question_generation.output_model(
                question="별빛역의 노선과 첫차는?", noncommittal=0
            )
            for _ in range(n)
        ]

    monkeypatch.setattr(relevancy.question_generation, "generate_multiple", generate_multiple)
    monkeypatch.setattr(
        relevancy, "calculate_similarity", lambda question, generated: np.array([0.2, 0.6, 1.0])
    )
    score = asyncio.run(
        relevancy._ascore(
            {"user_input": original_question, "response": answer, "reference": reference},
            callbacks=[],
        )
    )
    assert observed["input"] == {"response": answer}
    assert observed["n"] == 3
    assert original_question not in observed["prompt"]
    assert reference not in observed["prompt"]
    assert score == pytest.approx(0.6)


def test_generation_prompt_fingerprint_changes_with_shared_system_prompt(monkeypatch):
    before = service._generation_prompt_fingerprint()
    monkeypatch.setattr(
        service,
        "GENERATION_SYSTEM_PROMPT",
        service.GENERATION_SYSTEM_PROMPT + " 변경된 생성 지시입니다.",
    )
    assert service._generation_prompt_fingerprint() != before


def test_both_modes_use_same_generation_prompt_without_reference_leak(monkeypatch):
    from src.recommend import service as recommendation

    sample = GoldenSample(
        id="test",
        question="별빛 상품 가격은?",
        ground_truth="참조 정답 표식",
        question_type="single_hop",
        relevant_product_ids=["product-1"],
    )
    document = Document(
        id="product-1",
        page_content="별빛 상품 가격은 1000원이다.",
        metadata={"product_id": "product-1"},
    )
    observed = []

    class Generator:
        def with_structured_output(self, schema):
            return self

        def invoke(self, messages):
            observed.append(messages)
            return {"answer": "1000원이다.", "supported_product_ids": ["product-1"]}

    monkeypatch.setattr(service, "get_llm", Generator)
    monkeypatch.setattr(recommendation, "search_catalog", lambda query, **kwargs: [document])
    service._collect_pipeline([sample], RunRequest(mode="vector_only"))
    service._collect_pipeline([sample], RunRequest(mode="hybrid_rerank"))
    assert observed[0] == observed[1]
    assert observed[0][0] == ("system", service.GENERATION_SYSTEM_PROMPT)
    assert sample.ground_truth not in str(observed)


def test_bound_expensive_requests_and_require_paired_run_ids():
    with pytest.raises(ValidationError):
        RunRequest(max_samples=21)
    with pytest.raises(ValidationError):
        RunRequest(sample_ids=["same", "same"])
    with pytest.raises(ValidationError):
        RegressionRequest(baseline_run_id="a" * 32)
    with pytest.raises(ValidationError):
        RegressionRequest(baseline_run_id="../escape", improved_run_id="b" * 32)
