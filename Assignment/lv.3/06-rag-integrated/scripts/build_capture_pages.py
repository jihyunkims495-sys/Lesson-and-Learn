"""실측 JSON을 HTML로 표시합니다. 이 페이지를 브라우저에서 캡처합니다."""

import html
import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "runtime" / "verification"
DESTINATION = ROOT / "runtime" / "capture"
GROUPS = {
    "01-core": ("FastAPI 수명주기와 표준 오류 응답", ["validation"]),
    "02-chunks": ("청킹 전략 비교", ["chunk-preview"]),
    "03-policy-index": ("규정 문서 증분 인덱싱", ["policy-index-first", "policy-index-second"]),
    "04-policy-answer": ("부서 필터와 인용 출처", ["policy-answer", "policy-abstention"]),
    "05-catalog": ("상품 1,000건의 배치 적재와 재호출", ["catalog-first", "catalog-second"]),
    "06-hybrid": ("모델코드 하이브리드 검색", ["hybrid-search"]),
    "07-personalized": ("활동 로그 기반 개인화 추천", ["personalized"]),
    "08-dataset": ("카탈로그 기반 Golden QA", ["golden-dataset"]),
    "09-evaluation": ("RAGAS Baseline 진단", ["evaluation-vector_only"]),
    "10-regression": ("두 파이프라인의 회귀 검증", ["regression"]),
}


def summarize(name, record):
    value = dict(record)
    data = record.get("response", {}).get("data")
    if data and name.startswith("evaluation-"):
        value["response"] = {
            "success": True,
            "data": {
                key: data[key]
                for key in [
                    "mode",
                    "engine",
                    "ragas_version",
                    "generation_model",
                    "embedding_model",
                    "status",
                    "sample_count",
                    "top_k",
                    "metrics",
                    "diagnoses",
                ]
            },
        }
        value["response"]["data"]["per_sample"] = [
            {
                "sample_id": row["sample_id"],
                "metrics": row["metrics"],
                "diagnoses": [diagnosis["type"] for diagnosis in row["diagnoses"]],
            }
            for row in data["samples"]
        ]
    if data and name == "hybrid-search":
        value["response"] = {"success": True, "data": {**data, "results": data["results"][:3]}}
    return value


def build():
    DESTINATION.mkdir(parents=True, exist_ok=True)
    for slug, (title, names) in GROUPS.items():
        blocks = []
        if slug == "01-core":
            logs = ROOT / "runtime" / "server.log"
            if logs.exists():
                lines = [
                    line
                    for line in logs.read_text(encoding="utf-8-sig").splitlines()
                    if "lifespan" in line
                ]
                blocks.append(
                    "<h2>서버 시작 로그</h2><pre>" + html.escape("\n".join(lines)) + "</pre>"
                )
        for name in names:
            path = SOURCE / f"{name}.json"
            if not path.exists():
                continue
            record = json.loads(path.read_text(encoding="utf-8"))
            if record["status_code"] >= 500:
                continue
            rendered = json.dumps(summarize(name, record), ensure_ascii=False, indent=2)
            blocks.append(
                f"<h2>{html.escape(record['method'] + ' ' + record['endpoint'])}</h2>"
                f"<pre>{html.escape(rendered)}</pre>"
            )
        if not blocks:
            continue
        page = """<!doctype html><html lang="ko"><meta charset="utf-8"><title>CH4 API 실행</title>
<style>*{box-sizing:border-box}body{margin:0;background:#eef2f6;color:#162b43;font:18px 'Malgun Gothic',sans-serif}
main{max-width:1320px;margin:auto;padding:36px}header{border-bottom:3px solid #16a6a0;padding-bottom:20px;margin-bottom:24px}
.label{font-size:14px;letter-spacing:2px;color:#147f7a;font-weight:700}h1{font-size:30px;margin:9px 0}h2{font-size:19px;margin:24px 0 12px}
p{color:#506278;margin:8px 0}pre{background:white;border:1px solid #d5dfe9;border-radius:10px;padding:22px;
font:15px/1.65 Consolas,'Malgun Gothic',monospace;white-space:pre-wrap;overflow-wrap:anywhere;margin:0;box-shadow:0 4px 12px #142a4010}
</style><main><header><div class="label">CH4 · INTEGRATED RAG API</div>"""
        date = datetime.now().strftime("%Y-%m-%d")
        page += f"<h1>{html.escape(title)}</h1><p>실제 HTTP 요청·응답 및 서버 로그 · {date}</p></header>"
        page += "".join(blocks) + "</main></html>"
        (DESTINATION / f"{slug}.html").write_text(page, encoding="utf-8")
        print(slug)


if __name__ == "__main__":
    build()
