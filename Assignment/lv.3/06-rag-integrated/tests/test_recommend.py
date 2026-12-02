import json
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.documents import Document

from src.recommend import service
from src.recommend.schemas import HybridSearchRequest, PersonalizedRequest


def product(product_id="p1", price=100, category="노트북", model_code="16ZD90SP-KR0193", ram=16):
    return {
        "id": product_id,
        "name": f"테스트 {model_code}",
        "model_code": model_code,
        "category": category,
        "price": price,
        "specs": {"ram_gb": ram, "cpu": "Ultra 5"},
        "reviews": [],
    }


def document(item):
    return Document(
        id=f"product_{item['id']}",
        page_content=service.product_content(item),
        metadata={**item, "product_id": item["id"]},
    )


class FakeRepository:
    def __init__(self, documents=()):
        self.documents = list(documents)
        self.batch_lengths = []
        self.filters = []
        self.search_calls = 0

    def write_lock(self):
        return nullcontext()

    def list_documents(self, metadata_filter=None):
        self.filters.append(metadata_filter)
        # 의도적으로 필터를 무시해 애플리케이션의 추가 조건 검증도 확인한다.
        return self.documents[:]

    def upsert_documents(self, documents, ids):
        assert ids == [doc.id for doc in documents]
        self.documents.extend(documents)
        self.batch_lengths.append(len(documents))

    def search(self, query, k=5, metadata_filter=None):
        self.search_calls += 1
        self.filters.append(metadata_filter)
        return [(doc, 0.9) for doc in reversed(self.documents)][:k]


def configure(monkeypatch, repo, data_dir=None):
    monkeypatch.setattr(service, "get_repository", lambda collection: repo)
    monkeypatch.setattr(
        service,
        "get_settings",
        lambda: SimpleNamespace(product_collection="products", data_dir=data_dir),
    )


def test_model_tokenizer_preserves_complete_and_base_codes():
    tokens = service.tokenize("LG 16ZD90SP-KR0193 노트북")
    assert {"16zd90sp-kr0193", "16zd90sp", "kr0193", "노트북"} <= set(tokens)


def test_course_catalog_title_and_string_specs_are_preserved(monkeypatch, tmp_path):
    row = {
        "product_id": "course-1",
        "title": "LG 그램",
        "model_code": "16ZD90SP-KR0193",
        "category": "노트북",
        "price": 2500000,
        "specs": "1.19kg, 코어 울트라7, RTX4070 8GB, 64GB",
        "reviews": "개발용으로 좋음",
    }
    (tmp_path / "korean_products.json").write_text(json.dumps([row]), encoding="utf-8")
    repo = FakeRepository()
    configure(monkeypatch, repo, tmp_path)
    assert service.sync_catalog()["indexed_products"] == 1
    doc = repo.documents[0]
    assert doc.metadata["name"] == doc.metadata["title"] == row["title"]
    assert service.one_line_specs(doc) == row["specs"]
    parsed = service.parse_specs(row["specs"])
    assert parsed["ram_gb"] == 64
    assert service._spec_satisfied(doc, 32, "Ultra 7", "RTX 4070")
    assert not service._spec_satisfied(doc, 128, None, None)


def test_weighted_rrf_uses_one_based_rank_and_deduplicates():
    scores = service.weighted_rrf([["a", "b", "a"], ["b", "a"]], [0.6, 0.4])
    assert scores["a"] == pytest.approx(0.6 / 61 + 0.4 / 62)
    assert scores["b"] == pytest.approx(0.6 / 62 + 0.4 / 61)
    with pytest.raises(ValueError):
        HybridSearchRequest(query="노트북", bm25_weight=0, vector_weight=0)


def test_sync_batches_and_idempotency(monkeypatch, tmp_path):
    rows = [product(f"p{index}") for index in range(205)]
    rows.append(rows[0])
    (tmp_path / "korean_products.json").write_text(json.dumps(rows), encoding="utf-8")
    repo = FakeRepository()
    configure(monkeypatch, repo, tmp_path)
    first = service.sync_catalog()
    second = service.sync_catalog()
    assert first["indexed_products"] == 205
    assert first["skipped_products"] == 1
    assert repo.batch_lengths == [100, 100, 5]
    assert second["indexed_products"] == 0
    assert second["skipped_products"] == 206


def test_exact_model_is_first_and_both_filters_reach_dense(monkeypatch):
    exact = document(product("exact", price=100))
    wrong = document(product("wrong", price=90, model_code="16ZD90SP-KR0393"))
    expensive = document(product("expensive", price=500))
    other_category = document(product("phone", price=50, category="휴대폰"))
    repo = FakeRepository([wrong, exact, expensive, other_category])
    configure(monkeypatch, repo)
    results = service.search_catalog("16ZD90SP-KR0193", category="노트북", max_price=150)
    assert results[0].metadata["product_id"] == "exact"
    assert {doc.metadata["product_id"] for doc in results} == {"exact", "wrong"}
    expected_filter = {"$and": [{"category": {"$eq": "노트북"}}, {"price": {"$lte": 150}}]}
    assert repo.filters == [expected_filter, expected_filter]


def test_vector_baseline_has_no_exact_code_rerank(monkeypatch):
    exact = document(product("exact"))
    variant = document(product("variant", model_code="16ZD90SP-KR0393"))
    configure(monkeypatch, FakeRepository([exact, variant]))
    assert (
        service.search_catalog("16ZD90SP-KR0193", mode="vector_only")[0].metadata["product_id"]
        == "variant"
    )


@pytest.mark.parametrize("code_count", [1, 2])
def test_exact_models_survive_rrf_candidate_limit_when_dense_omits_them(monkeypatch, code_count):
    exact = [
        document(product(f"exact-{index}", model_code=f"AB1234-TARGET{index:02d}"))
        for index in range(code_count)
    ]
    distractors = [
        document(product(f"other-{index:03d}", model_code=f"AB1234-VARIANT{index:03d}"))
        for index in range(70)
    ]
    excluded = [
        document(product("over-budget", price=500, model_code=exact[0].metadata["model_code"])),
        document(
            product("wrong-category", category="휴대폰", model_code=exact[0].metadata["model_code"])
        ),
    ]

    class DenseOmittingExact(FakeRepository):
        def search(self, query, k=5, metadata_filter=None):
            self.filters.append(metadata_filter)
            return [(doc, 0.95) for doc in distractors[:k]]

    configure(monkeypatch, DenseOmittingExact([*exact, *distractors, *excluded]))
    query = " ".join([*(doc.metadata["model_code"] for doc in exact), "노트북"])
    hybrid = service.hybrid_search(query, query, top_k=30, category="노트북", max_price=150)
    expected_ids = {doc.metadata["product_id"] for doc in exact}
    assert {doc.metadata["product_id"] for doc in hybrid[:code_count]} == expected_ids
    results = service.search_catalog(query, top_k=code_count, category="노트북", max_price=150)
    assert {doc.metadata["product_id"] for doc in results} == expected_ids
    assert all(
        doc.metadata["price"] <= 150 and doc.metadata["category"] == "노트북" for doc in hybrid
    )


def test_personalized_cannot_reintroduce_out_of_budget_or_wrong_specs(monkeypatch):
    correct = document(product("correct", price=100, ram=32))
    small = document(product("small", price=80, ram=8))
    expensive = document(product("expensive", price=500, ram=32))
    repo = FakeRepository([correct, small, expensive])
    configure(monkeypatch, repo)

    class FakeLLM:
        def with_structured_output(self, schema):
            self.schema = schema
            return self

        def invoke(self, prompt):
            if self.schema is service.RewrittenQueryOutput:
                return {
                    "keyword_query": "노트북 RAM 32GB",
                    "semantic_query": "개발용 메모리 많은 노트북",
                }
            return {
                "products": [
                    {"product_id": "expensive", "reason": "잘못된 후보"},
                    {"product_id": "small", "reason": "잘못된 후보"},
                    {"product_id": "correct", "reason": "개발용 검색과 32GB RAM 조건에 맞습니다."},
                ]
            }

    monkeypatch.setattr(service, "get_llm", lambda: FakeLLM())
    request = PersonalizedRequest(
        activity_log={"recent_searches": ["개발용 노트북"], "budget": 150, "min_ram_gb": 32}
    )
    result = service.personalized(request)
    assert [item["product_id"] for item in result["recommendations"]] == ["correct"]
    assert "RAM 32GB" in result["recommendations"][0]["one_line_specs"]


@pytest.fixture
def original_catalog_product():
    rows = json.loads(
        (Path(__file__).resolve().parents[1] / "data" / "korean_products.json").read_text(
            encoding="utf-8"
        )
    )
    row = next(row for row in rows if row["product_id"] == "SKU-0193-16ZD90SP")
    return {**row, "id": row["product_id"], "name": row["title"]}


def test_bm25_keeps_single_exact_match_with_negative_idf_and_skips_dense(
    monkeypatch, original_catalog_product
):
    exact = document(original_catalog_product)
    repo = FakeRepository([exact])
    configure(monkeypatch, repo)
    results = service.hybrid_search(
        "16ZD90SP-KR0193", "unused semantic query", bm25_weight=1, vector_weight=0
    )
    assert [doc.metadata["product_id"] for doc in results] == [original_catalog_product["id"]]
    assert results[0].metadata["search_score"] == pytest.approx(1 / 61)
    assert repo.search_calls == 0


def test_bm25_keeps_zero_idf_match_but_excludes_nonmatching_document(monkeypatch):
    exact = document(product("exact"))
    other = document(product("other"))
    exact.page_content = "alpha"
    other.page_content = "beta"
    repo = FakeRepository([exact, other])
    configure(monkeypatch, repo)
    assert list(service.BM25Okapi([["alpha"], ["beta"]]).get_scores(["alpha"])) == [0, 0]
    results = service.hybrid_search("alpha", "unused", bm25_weight=1, vector_weight=0)
    assert [doc.metadata["product_id"] for doc in results] == ["exact"]
    assert repo.search_calls == 0


def test_bm25_no_token_overlap_returns_empty_without_dense_call(monkeypatch):
    repo = FakeRepository([document(product("p1"))])
    configure(monkeypatch, repo)
    assert service.hybrid_search("qzxvnomatch", "unused", bm25_weight=1, vector_weight=0) == []
    assert repo.search_calls == 0


def test_zero_bm25_weight_skips_sparse_index_and_preserves_dense_filters(monkeypatch):
    good = document(product("good", price=100))
    expensive = document(product("expensive", price=500))
    wrong_category = document(product("phone", category="휴대폰"))
    repo = FakeRepository([good, expensive, wrong_category])
    configure(monkeypatch, repo)

    def unexpected_sparse(*args, **kwargs):
        pytest.fail("BM25 weight 0 must not construct a sparse index")

    monkeypatch.setattr(service, "BM25Okapi", unexpected_sparse)
    results = service.hybrid_search(
        "unused", "휴대용 노트북", category="노트북", max_price=150, bm25_weight=0, vector_weight=1
    )
    assert [doc.metadata["product_id"] for doc in results] == ["good"]
    assert repo.search_calls == 1
    expected_filter = {"$and": [{"category": {"$eq": "노트북"}}, {"price": {"$lte": 150}}]}
    assert repo.filters == [expected_filter, expected_filter]


@pytest.mark.parametrize(
    ("query", "gpu", "ram"),
    [
        ("RTX4070 64GB 노트북", "RTX4070", 64),
        ("RTX4070 RAM 64GB", "RTX4070", 64),
        ("RTX4070 8GB / RAM 64GB / 512GB NVMe", "RTX4070", 64),
        ("RTX4070 8GB 64GB 512GB NVMe", "RTX4070", 64),
        ("RTX4070 VRAM 8GB 메모리 64GB SSD 512GB", "RTX4070 8GB", 64),
        ("RTX4070 GPU 메모리 8GB RAM 64GB", "RTX4070 8GB", 64),
        ("RTX4070 VRAM 8GB SSD 512GB", "RTX4070 8GB", None),
        ("RTX4070 그래픽 메모리 8GB, 512GB SSD", "RTX4070 8GB", None),
        ("RTX4070 8GB GPU 메모리, 512GB SSD", "RTX4070 8GB", None),
        ("램은 32기가, RTX4070", "RTX4070", 32),
        ("64GB 노트북", None, 64),
        ("512GB SSD 노트북", None, None),
        ("RAM 256GB 워크스테이션", None, 256),
    ],
)
def test_query_requirements_separate_gpu_model_ram_and_storage(query, gpu, ram):
    requirements = service.parse_query_requirements(query)
    assert requirements.gpu == gpu
    assert requirements.min_ram_gb == ram


def test_catalog_gpu_vram_and_system_ram_stay_distinct(original_catalog_product):
    parsed = service.parse_specs(original_catalog_product["specs"])
    assert parsed["cpu"] == "코어 울트라7"
    assert parsed["gpu"] == "RTX4070 8GB"
    assert parsed["ram_gb"] == 64
    assert (
        service.one_line_specs(document(original_catalog_product))
        == original_catalog_product["specs"]
    )


def configure_fake_llm(monkeypatch, chosen_ids):
    captured = {}

    class FakeLLM:
        def with_structured_output(self, schema):
            self.schema = schema
            return self

        def invoke(self, prompt):
            if self.schema is service.RewrittenQueryOutput:
                captured["rewrite_prompt"] = prompt
                return {"keyword_query": "RTX4070 RAM 64GB", "semantic_query": "휴대용 개발 노트북"}
            captured["rerank_prompt"] = prompt
            return {
                "products": [
                    {
                        "product_id": product_id,
                        "reason": "최근 검색과 실제 후보의 RAM·GPU 조건에 맞습니다.",
                    }
                    for product_id in chosen_ids
                ]
            }

    monkeypatch.setattr(service, "get_llm", lambda: FakeLLM())
    return captured


@pytest.mark.parametrize(
    "activity_overrides",
    [
        {},
        {"min_ram_gb": 64},
        {"gpu": "RTX4070"},
        {"min_ram_gb": 64, "gpu": "RTX4070 8GB", "cpu": "Ultra 7"},
    ],
)
def test_personalized_inferred_or_explicit_conditions_keep_original_product(
    monkeypatch, original_catalog_product, activity_overrides
):
    exact = document(original_catalog_product)
    configure(monkeypatch, FakeRepository([exact]))
    configure_fake_llm(monkeypatch, [original_catalog_product["id"]])
    request = PersonalizedRequest(
        query="휴대용 개발 노트북을 추천해 주세요.",
        category="노트북",
        activity_log={
            "recent_searches": ["RTX4070 64GB 노트북"],
            "clicked_product_ids": [original_catalog_product["id"]],
            "budget": 1800000,
            **activity_overrides,
        },
    )
    result = service.personalized(request)
    assert result["candidate_count"] == 1
    assert [item["product_id"] for item in result["recommendations"]] == [
        original_catalog_product["id"]
    ]


def test_personalized_excludes_budget_cpu_gpu_and_ram_variants(
    monkeypatch, original_catalog_product
):
    good = document(original_catalog_product)
    bad = [
        document({**original_catalog_product, "id": "expensive", "price": 1900000}),
        document({**original_catalog_product, "id": "wrong-category", "category": "휴대폰"}),
        document(
            {
                **original_catalog_product,
                "id": "wrong-cpu",
                "specs": "코어 울트라5, RTX4070 8GB, 64GB",
            }
        ),
        document(
            {
                **original_catalog_product,
                "id": "wrong-gpu",
                "specs": "코어 울트라7, RTX4060 8GB, 64GB",
            }
        ),
        document(
            {
                **original_catalog_product,
                "id": "wrong-ram",
                "specs": "코어 울트라7, RTX4070 8GB, 16GB",
            }
        ),
    ]
    # 가짜 문서도 각각 다른 실제 ID로 취급되게 한다.
    for doc in bad:
        doc.metadata["product_id"] = doc.metadata["id"]
    configure(monkeypatch, FakeRepository([good, *bad]))
    captured = configure_fake_llm(
        monkeypatch, [*(doc.metadata["product_id"] for doc in bad), original_catalog_product["id"]]
    )
    result = service.personalized(
        PersonalizedRequest(
            query="코어 울트라7 RTX4070 64GB 노트북",
            category="노트북",
            activity_log={"budget": 1800000},
        )
    )
    assert result["candidate_count"] == 1
    assert [item["product_id"] for item in result["recommendations"]] == [
        original_catalog_product["id"]
    ]
    for doc in bad:
        assert doc.metadata["product_id"] not in captured["rerank_prompt"]


@pytest.mark.parametrize("gpu", ["RTX4060", "RTX4070 16GB"])
def test_explicit_gpu_constraint_is_not_replaced_by_inferred_gpu(
    monkeypatch, original_catalog_product, gpu
):
    configure(monkeypatch, FakeRepository([document(original_catalog_product)]))
    captured = configure_fake_llm(monkeypatch, [original_catalog_product["id"]])
    result = service.personalized(
        PersonalizedRequest(
            activity_log={"recent_searches": ["RTX4070 64GB 노트북"], "gpu": gpu},
        )
    )
    assert result["candidate_count"] == 0
    assert result["recommendations"] == []
    assert "rerank_prompt" not in captured


@pytest.mark.parametrize(("vram", "expected_count"), [(8, 1), (16, 0)])
def test_explicit_query_vram_and_ram_are_checked_separately(
    monkeypatch, original_catalog_product, vram, expected_count
):
    configure(monkeypatch, FakeRepository([document(original_catalog_product)]))
    configure_fake_llm(monkeypatch, [original_catalog_product["id"]])
    result = service.personalized(
        PersonalizedRequest(
            query=f"RTX4070 VRAM {vram}GB, RAM 64GB 노트북",
            activity_log={"budget": 1800000},
        )
    )
    assert len(result["recommendations"]) == expected_count
