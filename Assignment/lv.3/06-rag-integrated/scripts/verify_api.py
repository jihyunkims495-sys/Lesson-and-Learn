"""실제 서버의 요청·응답을 보관합니다. 평가는 --stage evaluate로 명시합니다."""

import argparse
import json
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "runtime" / "verification"


def call(client, name, method, endpoint, body=None, expected=200):
    started = time.monotonic()
    response = client.request(method, endpoint, json=body)
    payload = response.json()
    record = {
        "method": method,
        "endpoint": endpoint,
        "request": body,
        "status_code": response.status_code,
        "recorded_at": datetime.now(UTC).isoformat(),
        "elapsed_seconds": round(time.monotonic() - started, 2),
        "response": payload,
    }
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / f"{name}.json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8"
    )
    print(f"{name}: HTTP {response.status_code}, {record['elapsed_seconds']}s", flush=True)
    if response.status_code != expected:
        raise RuntimeError(f"{name}: unexpected response ({payload.get('error')})")
    return payload.get("data")


def run(stage: str, base_url: str, expected_model: str = "gpt-5-mini"):
    with httpx.Client(base_url=base_url, timeout=1200) as client:
        health = call(client, "health", "GET", "/health")
        if health.get("llm_model") != expected_model:
            raise RuntimeError("실행 중인 LLM 모델이 검증 대상으로 지정한 모델과 다릅니다.")
        if stage in {"core", "all"}:
            call(client, "validation", "POST", "/v1/chatbot/ask", {"question": ""}, 422)
            call(
                client,
                "chunk-preview",
                "POST",
                "/v1/chatbot/chunks/preview",
                {
                    "small_chunk_size": 120,
                    "large_chunk_size": 400,
                    "chunk_overlap": 20,
                },
            )
            first = call(client, "policy-index-first", "POST", "/v1/chatbot/documents/index", {})
            second = call(client, "policy-index-second", "POST", "/v1/chatbot/documents/index", {})
            assert first["total_chunks"] == second["skipped_chunks"]
            assert second["indexed_chunks"] == 0
            first = call(client, "catalog-first", "POST", "/v1/recommend/catalog/sync", {})
            second = call(client, "catalog-second", "POST", "/v1/recommend/catalog/sync", {})
            assert first["total_products"] == 1000
            assert second["skipped_products"] == 1000 and second["indexed_products"] == 0
        if stage in {"chatbot", "all"}:
            answer = call(
                client,
                "policy-answer",
                "POST",
                "/v1/chatbot/ask",
                {
                    "question": "재택근무는 주 몇 회 가능하고 언제까지 신청해야 하나요?",
                    "department": "인사",
                    "score_threshold": 0.25,
                },
            )
            assert answer["sources"] and "2회" in answer["answer"]
            assert all(source["department"] == "인사" for source in answer["sources"])
            empty = call(
                client,
                "policy-abstention",
                "POST",
                "/v1/chatbot/ask",
                {
                    "question": "재택근무 횟수는?",
                    "department": "존재하지않는부서",
                    "score_threshold": 0.25,
                },
            )
            assert empty["sources"] == []
        if stage in {"recommend", "all"}:
            search = call(
                client,
                "hybrid-search",
                "POST",
                "/v1/recommend/search/hybrid",
                {
                    "query": "16ZD90SP-KR0193 코어 울트라7 RTX4070 64GB",
                    "category": "노트북",
                    "max_price": 1800000,
                    "top_k": 3,
                },
            )
            assert search["results"][0]["model_code"] == "16ZD90SP-KR0193"
            personalized = call(
                client,
                "personalized",
                "POST",
                "/v1/recommend/personalized",
                {
                    "query": "외부 미팅에 들고 다니며 도커와 로컬 LLM을 실행할 노트북을 추천해줘",
                    "category": "노트북",
                    "top_k": 2,
                    "activity_log": {
                        "recent_searches": ["16ZD90SP-KR0193", "RTX4070 64GB 노트북"],
                        "clicked_product_ids": ["SKU-0193-16ZD90SP"],
                        "budget": 1800000,
                        "preferences": ["가벼운 무게", "도커 컨테이너와 로컬 LLM"],
                    },
                },
            )
            assert personalized["recommendations"]
            assert all(item["price"] <= 1800000 for item in personalized["recommendations"])
            from src.recommend.service import parse_specs

            assert all(
                parse_specs(item["specs"]).get("ram_gb", 0) >= 64
                and "rtx4070"
                in str(parse_specs(item["specs"]).get("gpu", "")).lower().replace(" ", "")
                for item in personalized["recommendations"]
            )
        if stage == "evaluate":
            dataset = call(client, "golden-dataset", "GET", "/v1/evaluations/dataset")
            assert dataset["count"] == 3
            runs = []
            for mode in ("vector_only", "hybrid_rerank"):
                print(f"Starting RAGAS: {mode}, 3 samples × 4 metrics", flush=True)
                result = call(
                    client,
                    f"evaluation-{mode}",
                    "POST",
                    "/v1/evaluations/run",
                    {
                        "mode": mode,
                        "max_samples": 3,
                        "top_k": 3,
                    },
                )
                runs.append(result["run_id"])
                assert result["generation_model"] == expected_model
                assert result["metrics_complete"]
                assert all(count == 3 for count in result["metric_sample_counts"].values())
                print(json.dumps(result["metrics"], ensure_ascii=False), flush=True)
            result = call(
                client,
                "regression",
                "POST",
                "/v1/evaluations/regression",
                {
                    "baseline_run_id": runs[0],
                    "improved_run_id": runs[1],
                },
            )
            print(json.dumps(result, ensure_ascii=False, indent=2), flush=True)
            assert result["regression_passed"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--stage", choices=["core", "chatbot", "recommend", "evaluate", "all"], default="all"
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:8014")
    parser.add_argument("--expected-model", default="gpt-5-mini")
    options = parser.parse_args()
    run(options.stage, options.base_url, options.expected_model)
