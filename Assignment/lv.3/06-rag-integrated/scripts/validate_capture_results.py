"""저장된 HTTP 실행 기록을 검증합니다. 서버나 모델을 호출하지 않습니다."""

import argparse
import hashlib
import json
import math
import re
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
METRICS = ("context_precision", "context_recall", "faithfulness", "answer_relevancy")
CASES = {
    "health": ("GET", "/health", 200),
    "validation": ("POST", "/v1/chatbot/ask", 422),
    "chunk-preview": ("POST", "/v1/chatbot/chunks/preview", 200),
    "policy-index-first": ("POST", "/v1/chatbot/documents/index", 200),
    "policy-index-second": ("POST", "/v1/chatbot/documents/index", 200),
    "policy-answer": ("POST", "/v1/chatbot/ask", 200),
    "policy-abstention": ("POST", "/v1/chatbot/ask", 200),
    "catalog-first": ("POST", "/v1/recommend/catalog/sync", 200),
    "catalog-second": ("POST", "/v1/recommend/catalog/sync", 200),
    "hybrid-search": ("POST", "/v1/recommend/search/hybrid", 200),
    "personalized": ("POST", "/v1/recommend/personalized", 200),
    "golden-dataset": ("GET", "/v1/evaluations/dataset", 200),
    "evaluation-vector_only": ("POST", "/v1/evaluations/run", 200),
    "evaluation-hybrid_rerank": ("POST", "/v1/evaluations/run", 200),
    "regression": ("POST", "/v1/evaluations/regression", 200),
}
IMAGES = (
    "01-core",
    "02-chunks",
    "03-policy-index",
    "04-policy-answer",
    "05-catalog",
    "06-hybrid",
    "07-personalized",
    "08-dataset",
    "09-evaluation",
    "10-regression",
)
ABSTENTION = "제공된 사내 규정에서 답변의 근거를 찾을 수 없습니다. 담당 부서에 문의해 주세요."


def fingerprint(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def timestamp(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is None:
        raise ValueError("Timestamp must include a timezone")
    return result.astimezone(UTC)


def metric(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
        and 0 <= value <= 1
    )


def close(left, right):
    return (
        isinstance(left, (int, float))
        and not isinstance(left, bool)
        and isinstance(right, (int, float))
        and not isinstance(right, bool)
        and math.isfinite(left)
        and math.isfinite(right)
        and math.isclose(left, right, rel_tol=1e-8, abs_tol=1e-8)
    )


def hardware(specs):
    """카탈로그의 원문 스펙에서 RAM과 GPU만 독립적으로 확인합니다."""
    if isinstance(specs, dict):
        return specs.get("ram_gb", 0), str(specs.get("gpu", ""))
    ram = 0
    gpu = ""
    for segment in re.split(r"[,|/]", specs):
        match = re.search(r"(?:RTX|GTX)\s*\d+", segment, re.IGNORECASE)
        if match:
            gpu = match.group(0)
        memory = re.fullmatch(r"\s*(\d+)\s*GB\s*", segment, re.IGNORECASE)
        if memory:
            ram = int(memory.group(1))
    return ram, gpu


class Audit:
    def __init__(self, root, records, not_before=None, check_images=False):
        self.root = root
        self.directory = records
        self.not_before = not_before
        self.check_images = check_images
        self.records = {}
        self.errors = []
        self.checks = 0
        self.catalog = {}
        self.golden = []

    def require(self, case, check, condition):
        self.checks += 1
        if not condition:
            self.errors.append({"case": case, "check": check})

    def read(self, case, path):
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            self.require(case, "readable_json", False)
            return None

    def perform(self, case, function):
        try:
            function()
        except (KeyError, TypeError, ValueError, AttributeError, IndexError, OverflowError):
            # 파일 내용이나 예외 원문을 표시하지 않고 알려진 케이스명만 보고합니다.
            self.require(case, "complete_expected_structure", False)

    def data(self, case):
        return self.records[case]["response"]["data"]

    def load(self):
        catalog = self.read("catalog-data", self.root / "data" / "korean_products.json")
        if catalog is not None:
            self.catalog_source = catalog
            rows = catalog.get("products", []) if isinstance(catalog, dict) else catalog
            self.catalog = {str(row.get("product_id", row.get("id"))): row for row in rows}
            self.require(
                "catalog-data",
                "1000_unique_original_products",
                len(rows) == len(self.catalog) == 1000,
            )
        golden = self.read("golden-data", self.root / "data" / "golden_qa.json")
        if golden is not None:
            rows = golden.get("samples", []) if isinstance(golden, dict) else golden
            self.golden = [
                {**row, "category": row.get("category"), "max_price": row.get("max_price")}
                for row in rows
            ]
        for case, (method, endpoint, status) in CASES.items():
            record = self.read(case, self.directory / f"{case}.json")
            if not isinstance(record, dict):
                continue
            self.records[case] = record
            self.require(
                case,
                "method_and_endpoint",
                record.get("method") == method and record.get("endpoint") == endpoint,
            )
            self.require(case, "expected_http_status", record.get("status_code") == status)
            response = record.get("response")
            self.require(
                case,
                "standard_response",
                isinstance(response, dict)
                and response.get("success") is (status == 200)
                and {"data", "error"} <= set(response),
            )
        if self.not_before is None and "health" in self.records:
            self.not_before = timestamp(self.records["health"]["recorded_at"])
        self.require("session", "freshness_barrier_available", self.not_before is not None)
        for case, record in self.records.items():
            self.perform(
                case,
                lambda case=case, record=record: self.require(
                    case,
                    "recorded_in_current_session",
                    self.not_before is not None
                    and timestamp(record["recorded_at"]) >= self.not_before,
                ),
            )

    def validate_health(self):
        values = self.data("health")
        self.require(
            "health",
            "ready_openai_gpt5mini_pgvector",
            values.get("status") == "ready"
            and values.get("llm_provider") == "openai"
            and values.get("llm_model") == "gpt-5-mini"
            and values.get("vector_backend") == "pgvector",
        )

    def validate_validation(self):
        response = self.records["validation"]["response"]
        error = response["error"]
        self.require(
            "validation",
            "422_field_error",
            response["data"] is None
            and error["code"] == "VALIDATION_ERROR"
            and any(item["field"] == "body.question" for item in error["details"]),
        )

    def validate_chunks(self):
        values = self.data("chunk-preview")
        comparisons = {item["strategy"]: item for item in values["comparisons"]}
        self.require(
            "chunk-preview",
            "small_has_more_chunks_than_large",
            comparisons["small"]["chunk_count"] > comparisons["large"]["chunk_count"] > 0,
        )
        self.require(
            "chunk-preview",
            "samples_present",
            all(
                item["samples"] and all(sample["content"] for sample in item["samples"])
                for item in comparisons.values()
            ),
        )

    def validate_indexing(self):
        first, second = self.data("policy-index-first"), self.data("policy-index-second")
        self.require(
            "policy-index-second",
            "first_call_precedes_second",
            timestamp(self.records["policy-index-first"]["recorded_at"])
            <= timestamp(self.records["policy-index-second"]["recorded_at"]),
        )
        self.require(
            "policy-index-first",
            "fresh_document_index",
            first["indexed_chunks"] == first["total_chunks"] > 0 and first["skipped_chunks"] == 0,
        )
        self.require(
            "policy-index-second",
            "unchanged_document_skipped",
            second["indexed_chunks"] == 0
            and second["skipped_chunks"] == second["total_chunks"] == first["total_chunks"]
            and second["deleted_chunks"] == 0,
        )
        first, second = self.data("catalog-first"), self.data("catalog-second")
        self.require(
            "catalog-second",
            "first_call_precedes_second",
            timestamp(self.records["catalog-first"]["recorded_at"])
            <= timestamp(self.records["catalog-second"]["recorded_at"]),
        )
        self.require(
            "catalog-first",
            "1000_products_in_10_batches_of_100",
            first["total_products"] == first["indexed_products"] == 1000
            and first["batch_count"] == 10
            and first["batch_size"] == 100
            and first["skipped_products"] == 0,
        )
        self.require(
            "catalog-second",
            "all_products_skipped_without_batches",
            second["total_products"] == second["skipped_products"] == 1000
            and second["indexed_products"] == second["batch_count"] == 0,
        )

    def validate_policy(self):
        values = self.data("policy-answer")
        inline = [int(value) for value in re.findall(r"\[(\d+)\]", values["answer"])]
        sources = values["sources"]
        source_numbers = [source["citation_number"] for source in sources]
        self.require(
            "policy-answer",
            "actual_hr_citations_only",
            bool(inline)
            and set(inline) == set(values["cited_numbers"]) == set(source_numbers)
            and len(source_numbers) == len(set(source_numbers))
            and all(source["department"] == "인사" for source in sources),
        )
        self.require(
            "policy-answer",
            "remote_work_answer",
            bool(re.search(r"2\s*(?:회|번)", values["answer"]))
            and bool(re.search(r"(?:오후\s*3\s*시|15\s*시|15:00)", values["answer"])),
        )
        empty = self.data("policy-abstention")
        self.require(
            "policy-abstention",
            "unknown_department_abstains",
            empty["answer"] == ABSTENTION
            and empty["sources"] == empty["cited_numbers"] == []
            and self.records["policy-abstention"]["request"]["department"] != "인사",
        )

    def original_product(self, case, item):
        product_id = str(item.get("product_id", item.get("id")))
        source = self.catalog.get(product_id)
        self.require(case, "product_id_in_original_catalog", source is not None)
        if source is not None:
            self.require(
                case,
                "original_product_price_model_and_specs",
                all(
                    item.get(key) == source.get(key)
                    for key in ("price", "model_code", "category", "specs")
                ),
            )
        return source

    def validate_recommendation(self):
        request = self.records["hybrid-search"]["request"]
        self.require(
            "hybrid-search",
            "requested_model_budget_and_category",
            "16ZD90SP-KR0193" in request["query"]
            and request["max_price"] == 1800000
            and request["category"] == "노트북",
        )
        hits = self.data("hybrid-search")["results"]
        self.require(
            "hybrid-search",
            "exact_model_rank_one",
            bool(hits) and hits[0]["model_code"] == "16ZD90SP-KR0193",
        )
        for item in hits:
            self.original_product("hybrid-search", item)
            self.require(
                "hybrid-search",
                "budget_and_category",
                item["price"] <= 1800000 and item["category"] == "노트북",
            )
        values = self.data("personalized")
        rewritten = values["rewritten_query"]
        self.require(
            "personalized",
            "distinct_nonempty_rewritten_queries",
            bool(rewritten["keyword_query"].strip())
            and bool(rewritten["semantic_query"].strip())
            and rewritten["keyword_query"] != rewritten["semantic_query"],
        )
        items = values["recommendations"]
        self.require(
            "personalized",
            "two_unique_recommendations",
            len(items) == 2 and len({item["product_id"] for item in items}) == 2,
        )
        for item in items:
            source = self.original_product("personalized", item)
            ram, gpu = hardware(source["specs"] if source else item["specs"])
            self.require(
                "personalized",
                "budget_ram_and_gpu",
                item["price"] <= 1800000
                and item["category"] == "노트북"
                and ram >= 64
                and "rtx4070" in gpu.casefold().replace(" ", ""),
            )
            self.require(
                "personalized",
                "reason_and_single_line_specs",
                bool(item["reason"].strip())
                and bool(item["one_line_specs"].strip())
                and "\n" not in item["one_line_specs"]
                and "\r" not in item["one_line_specs"],
            )
            if source is not None and isinstance(source["specs"], str):
                self.require(
                    "personalized",
                    "one_line_specs_preserve_source",
                    item["one_line_specs"] == " ".join(source["specs"].splitlines()),
                )

    def validate_dataset(self):
        data = self.data("golden-dataset")
        rows = data["samples"]
        self.require(
            "golden-dataset",
            "three_distinct_question_types",
            data["count"] == len(rows) == 3
            and len({row["id"] for row in rows}) == 3
            and {row["question_type"] for row in rows}
            == {"exact_keyword", "single_hop", "multi_hop"},
        )
        self.require("golden-dataset", "original_golden_samples", rows == self.golden)
        self.require(
            "golden-dataset",
            "dataset_fingerprint",
            data["dataset_fingerprint"] == fingerprint(rows),
        )
        self.require(
            "golden-dataset",
            "catalog_references",
            all(
                row["relevant_product_ids"]
                and set(row["relevant_product_ids"]) <= set(self.catalog)
                for row in rows
            ),
        )

    def validate_evaluation(self, mode):
        case = f"evaluation-{mode}"
        data = self.data(case)
        self.require(
            case,
            "run_created_in_current_session",
            self.not_before is not None and timestamp(data["created_at"]) >= self.not_before,
        )
        self.require(
            case,
            "requested_mode_and_top_k",
            self.records[case]["request"]["mode"] == mode
            and self.records[case]["request"]["top_k"] == 3,
        )
        self.require(
            case,
            "mode_and_complete_ragas_run",
            data["mode"] == mode
            and data["engine"] == "ragas"
            and data["status"] == "complete"
            and data["metrics_complete"] is True
            and data["sample_count"] == 3
            and data["top_k"] == 3,
        )
        self.require(
            case,
            "required_generation_model_and_reasoning",
            data["generation_model"] == "gpt-5-mini"
            and data["generation_config"]["model"] == "gpt-5-mini"
            and data["generation_config"]["provider"] == "openai"
            and data["generation_config"]["reasoning_effort"] == "low",
        )
        self.require(
            case, "pgvector_retrieval", data["retrieval_config"]["vector_backend"] == "pgvector"
        )
        self.require(
            case,
            "four_metrics_three_valid_samples",
            set(data["metrics"]) == set(METRICS) == set(data["metric_sample_counts"])
            and all(
                metric(data["metrics"][name]) and data["metric_sample_counts"][name] == 3
                for name in METRICS
            ),
        )
        self.require(
            case,
            "sample_selection_matches_golden",
            data["sample_ids"] == [row["id"] for row in self.golden] and len(data["samples"]) == 3,
        )
        self.require(
            case,
            "catalog_and_dataset_fingerprints",
            data["catalog_fingerprint"] == fingerprint(self.catalog_source)
            and data["dataset_fingerprint"] == fingerprint(self.golden),
        )
        for field in (
            "generation_config",
            "embedding_config",
            "retrieval_config",
            "evaluation_config",
        ):
            self.require(
                case,
                f"{field}_fingerprint",
                data[field + "_fingerprint"] == fingerprint(data[field]),
            )
        evaluator = data["evaluation_config"]
        relevance = next(
            item for item in evaluator["metrics"] if item["name"] == "answer_relevancy"
        )
        self.require(
            case,
            "korean_evaluator_preserves_three_questions_and_seed",
            {item["name"] for item in evaluator["metrics"]} == set(METRICS)
            and relevance["strictness"] == 3
            and relevance["prompts"]["response_relevance_prompt"]["language"] == "korean"
            and evaluator["seed"] == 42
            and bool(re.fullmatch(r"[0-9a-f]{64}", data["generation_prompt_fingerprint"])),
        )
        golden_by_id = {row["id"]: row for row in self.golden}
        for row in data["samples"]:
            original = golden_by_id[row["sample_id"]]
            self.require(
                case,
                "sample_metrics_complete",
                row["missing_metrics"] == []
                and set(row["metrics"]) == set(METRICS)
                and all(metric(row["metrics"][name]) for name in METRICS),
            )
            self.require(
                case,
                "sample_golden_provenance",
                row["question"] == original["question"]
                and row["ground_truth"] == original["ground_truth"]
                and row["relevant_product_ids"] == original["relevant_product_ids"],
            )
            self.require(
                case,
                "retrieval_and_answer_provenance",
                set(row["retrieved_product_ids"]) <= set(self.catalog)
                and set(row["supported_product_ids"]) <= set(row["retrieved_product_ids"])
                and len(row["contexts"]) == len(row["retrieved_product_ids"]) <= 3
                and bool(row["answer"].strip()),
            )
        self.require(
            case,
            "sample_ids_are_unique_and_complete",
            {row["sample_id"] for row in data["samples"]} == set(data["sample_ids"])
            and len({row["sample_id"] for row in data["samples"]}) == 3,
        )
        self.require(
            case,
            "aggregates_match_sample_means",
            all(
                close(
                    data["metrics"][name], sum(row["metrics"][name] for row in data["samples"]) / 3
                )
                for name in METRICS
            ),
        )
        if mode == "vector_only":
            diagnoses = data["diagnoses"] + [
                item for row in data["samples"] for item in row["diagnoses"]
            ]
            self.require(
                case,
                "retrieval_failure_with_prescription",
                any(
                    item["type"] == "RETRIEVAL_FAILURE" and item["prescription"].strip()
                    for item in diagnoses
                ),
            )

    def validate_regression(self):
        before = self.data("evaluation-vector_only")
        after = self.data("evaluation-hybrid_rerank")
        report = self.data("regression")
        comparable = (
            "sample_ids",
            "top_k",
            "dataset_fingerprint",
            "catalog_fingerprint",
            "generation_model",
            "generation_config",
            "generation_config_fingerprint",
            "generation_prompt_fingerprint",
            "embedding_model",
            "embedding_config",
            "embedding_config_fingerprint",
            "retrieval_config",
            "retrieval_config_fingerprint",
            "evaluation_config",
            "evaluation_config_fingerprint",
            "ragas_version",
        )
        self.require(
            "regression",
            "identical_evaluation_conditions",
            all(key in before and key in after and before[key] == after[key] for key in comparable),
        )
        self.require(
            "regression",
            "fresh_run_ids_and_selection",
            before["run_id"] != after["run_id"]
            and report["baseline_run_id"] == before["run_id"]
            and report["improved_run_id"] == after["run_id"]
            and report["sample_ids"] == before["sample_ids"]
            and report["top_k"] == 3,
        )
        deltas = {name: after["metrics"][name] - before["metrics"][name] for name in METRICS}
        self.require(
            "regression",
            "actual_metrics_and_deltas",
            all(
                close(report["baseline_metrics"][name], before["metrics"][name])
                and close(report["improved_metrics"][name], after["metrics"][name])
                and close(report["improvement_delta"][name], deltas[name])
                for name in METRICS
            ),
        )
        mean_delta = sum(deltas.values()) / len(METRICS)
        self.require(
            "regression", "actual_mean_delta", close(report["mean_improvement_delta"], mean_delta)
        )
        thresholds = report["thresholds"]
        floors = {name: 0.8 if name == "faithfulness" else 0.7 for name in METRICS}
        self.require(
            "regression",
            "default_thresholds_not_weakened",
            close(thresholds["no_degradation_tolerance"], 0.03)
            and close(thresholds["minimum_mean_improvement"], 0.01)
            and close(thresholds["absolute_floor"], 0.7)
            and all(
                close(thresholds["effective_metric_floors"][name], floors[name]) for name in METRICS
            ),
        )
        expected = {
            "complete_metrics": before["metrics_complete"] is True
            and after["metrics_complete"] is True
            and all(
                metric(value) for value in (*before["metrics"].values(), *after["metrics"].values())
            ),
            "no_degradation": all(value >= -0.03 for value in deltas.values()),
            "absolute_floor": all(after["metrics"][name] >= floors[name] for name in METRICS),
            "minimum_mean_improvement": mean_delta >= 0.01,
        }
        self.require(
            "regression",
            "all_checks_recomputed_and_passed",
            set(report["checks"]) == set(expected)
            and all(report["checks"][name] is result for name, result in expected.items())
            and all(expected.values())
            and report["regression_passed"] is True,
        )

    def validate_images(self):
        from PIL import Image

        for name in IMAGES:
            path = self.root / "docs" / "images" / f"{name}.jpg"
            try:
                with Image.open(path) as image:
                    self.require(
                        name, "readable_jpeg", image.format == "JPEG" and min(image.size) >= 100
                    )
                    image.verify()
                self.require(
                    name,
                    "image_created_in_current_session",
                    self.not_before is not None
                    and datetime.fromtimestamp(path.stat().st_mtime, UTC) >= self.not_before,
                )
            except (OSError, ValueError):
                self.require(name, "readable_jpeg", False)

    def run(self):
        self.perform("inputs", self.load)
        for case, function in (
            ("health", self.validate_health),
            ("validation", self.validate_validation),
            ("chunk-preview", self.validate_chunks),
            ("indexing", self.validate_indexing),
            ("policy", self.validate_policy),
            ("recommendation", self.validate_recommendation),
            ("golden-dataset", self.validate_dataset),
            ("evaluation-vector_only", lambda: self.validate_evaluation("vector_only")),
            ("evaluation-hybrid_rerank", lambda: self.validate_evaluation("hybrid_rerank")),
            ("regression", self.validate_regression),
        ):
            self.perform(case, function)
        if self.check_images:
            self.perform("images", self.validate_images)
        return {
            "passed": not self.errors,
            "expected_model": "gpt-5-mini",
            "case_count": len(self.records),
            "check_count": self.checks,
            "failed_cases": sorted({item["case"] for item in self.errors}),
            "errors": self.errors,
            "images_checked": self.check_images,
            "image_content_requires_manual_review": True,
        }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records-dir", type=Path, default=ROOT / "runtime" / "verification")
    parser.add_argument(
        "--not-before", help="검증 세션 시작 ISO 8601 시각. 기본값은 최초 health 기록 시각"
    )
    parser.add_argument(
        "--check-images", action="store_true", help="10개 JPEG의 형식과 새 세션 생성 여부도 검사"
    )
    options = parser.parse_args()
    try:
        barrier = timestamp(options.not_before) if options.not_before else None
    except ValueError:
        print(
            json.dumps(
                {
                    "passed": False,
                    "errors": [{"case": "configuration", "check": "valid_not_before_timestamp"}],
                }
            )
        )
        return 1
    result = Audit(ROOT, options.records_dir, barrier, options.check_images).run()
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":"), allow_nan=False))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
