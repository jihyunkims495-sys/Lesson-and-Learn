# 코드 흐름 따라가기

이 프로젝트는 규정 문서를 찾아 답하는 챗봇, 상품을 찾아 추천하는 검색기, 검색과 답변의 품질을 측정하는 평가기로 구성된다. 요청 하나가 어떤 함수를 거쳐 결과가 되는지 따라가면 각 기능의 역할을 구분할 수 있다.

```mermaid
flowchart LR
    A[HTTP 요청] --> B[Pydantic 입력 검증]
    B --> C[라우터와 도메인 서비스]
    C --> D[DocumentRepository]
    C --> E[LLM 구조화 출력]
    D --> C
    E --> C
    C --> F[APIResponse 응답]
```

## 1. 서버 시작과 공통 의존성

시작점은 [create_app과 lifespan](../src/main.py)이다. `create_app()`은 세 도메인의 라우터와 전역 예외 처리기를 등록한다. 서버가 시작되면 `lifespan()`이 로거를 설정하고, `ensure_sample_data()`로 기본 규정 텍스트를 준비한 뒤 규정·상품 컬렉션을 초기화한다. 컬렉션 초기화 단계에서는 문서 임베딩을 호출하지 않는다. 실제 문서 적재는 각 인덱싱 API가 담당한다.

서비스는 [get_settings](../shared/core/config.py), [get_llm·get_embeddings·get_vector_store](../shared/core/vector_store.py), [get_repository](../shared/core/storage.py)를 호출하여 필요한 의존성을 공급받는다. 팩토리의 반환 타입은 `BaseChatModel`, `Embeddings`, `VectorStore`, `DBConnection` 같은 추상 타입이며, 저장소 작업은 `DocumentRepository` Protocol로 통일한다.

`LLM_PROVIDER=openai|ollama`와 `LLM_MODEL`은 채팅 모델을 선택하고, `EMBEDDING_PROVIDER=openai|ollama`와 `EMBEDDING_MODEL`은 임베딩을 별도로 선택한다. Ollama 연결 주소는 `OLLAMA_BASE_URL`로 지정한다. `VECTOR_BACKEND=pgvector|memory`를 바꿔도 도메인의 인덱싱·검색 호출은 같다. PGVector는 코사인 거리와 JSONB를 사용하며, [메모리 벡터 저장소](../shared/core/memory_vector_store.py)도 같은 메타데이터 필터와 유사도 임계치 계약을 유지한다. 메모리 인덱스는 프로세스 재시작 시 초기화된다.

PGVector 테이블의 기본키는 컬렉션 전체에서 고유하다. 저장소는 `_physical_id()`로 컬렉션 이름의 SHA-256 이름 공간을 붙여 저장하고, `_logical_id()`로 원래 ID를 복원해 반환한다. 서로 다른 컬렉션에서 같은 한글 문서 ID를 사용하더라도 한쪽의 갱신·삭제가 다른 쪽을 변경하지 않는다. 도메인에서 사용하는 청크 ID·상품 ID와 메타데이터는 유지한다.

정상 결과는 [APIResponse.ok](../shared/core/schemas.py)로 감싼다. [register_exception_handlers](../shared/core/exception_handlers.py)는 비즈니스 오류, 입력 검증 오류, HTTP 오류, 미처리 오류를 같은 실패 응답 형태로 변환한다. 예를 들어 빈 질문이나 범위를 벗어난 `top_k`는 서비스 실행 전에 검증되며, HTTP 422와 필드별 오류 정보를 반환한다.

## 2. 규정 문서가 인용 답변이 되는 과정

[규정 서비스](../src/chatbot/service.py)의 `preview_chunks()`는 같은 텍스트를 두 크기로 나누어 청크 수와 앞부분 샘플을 비교한다. `RecursiveCharacterTextSplitter`는 문단, 줄바꿈, 문장, 공백 순서의 구분자를 사용한다. `chunk_overlap`은 이웃 청크에 일부 내용을 겹쳐 문장 주변의 맥락을 보존하는 설정이다.

`index_documents()`의 순서는 다음과 같다.

1. 컬렉션의 `write_lock()`을 얻고 `_fetch_existing_hashes()`로 해당 문서의 기존 청크를 조회한다.
2. 새 청크의 UTF-8 본문으로 SHA-256을 계산하고 `{doc_id}_{chunk_index}_{content_hash[:8]}` 형식의 ID를 만든다.
3. 기존 ID·본문·메타데이터를 비교한다. 모두 같으면 `skipped_chunks`를 늘리고 임베딩 호출을 건너뛴다.
4. 새 청크·변경 청크와 이번 문서 버전에 더 이상 없는 청크 ID를 모은다. 본문이 같아도 제목이나 부서가 바뀌면 갱신 대상에 넣는다.
5. `replace_documents()`로 변경 청크 적재와 이전 청크 삭제를 한 번에 반영한다.

이 순서 덕분에 같은 문서를 재전송해도 중복 청크가 쌓이지 않는다. PGVector 저장소는 외부 임베딩 요청을 먼저 완료한 뒤 DB 트랜잭션 안에서 새 청크 적재와 이전 청크 삭제를 처리한다. 어느 쓰기 단계든 실패하면 전체 교체를 롤백하므로 읽기 요청은 일부만 갱신된 문서를 보지 않는다. 메모리 저장소는 새 상태를 완성한 후 잠금 안에서 전체 상태를 교체한다. `write_lock()`은 여러 쓰기 요청의 조회와 교체가 겹쳐 같은 청크를 중복 처리하는 일을 막는다.

`ask_policy()`는 `department`를 JSONB 필터로 전달하고, `similarity_score_threshold` Retriever로 `score_threshold` 이상의 문서를 찾는다. 부서 필터는 검색 전에 적용되며, 반환 경계에서도 부서를 다시 확인한다. 이 필터는 요청한 검색 범위를 제한하는 기능이며 사용자 인증이나 부서별 접근 권한을 판정하는 기능과는 구분된다.

검색 문서에는 `[1]`, `[2]`에 대응하는 번호를 붙인다. LLM은 [CitedAnswerOutput](../src/chatbot/schemas.py) 형식으로 `answer`와 `cited_numbers`를 반환한다. 구조화 호출 과정의 `OutputParserException`과 결과 검증의 `ValidationError`를 모두 처리하여, 형식이 깨졌을 때도 고정 안내 문구와 빈 출처 목록을 반환한다. 서비스는 답변 본문의 `[n]`과 `cited_numbers`가 일치하는지, 번호가 실제 검색 범위 안에 있는지 검사한 뒤 사용한 번호의 메타데이터만 `sources`로 반환한다. 근거가 없거나 인용 연결이 잘못된 경우도 같은 안내로 처리한다. 번호 연결 검사와 함께 답변 문장의 내용도 근거에 맞는지 살펴보는 것이 필요하다.

예를 들어 기본 규정 적재 후 다음 요청을 보내면, 인사 부서 문서 안에서 재택근무 신청 횟수에 대한 근거를 찾는다.

```http
POST /v1/chatbot/ask
Content-Type: application/json

{"question":"재택근무는 주 몇 회까지 신청할 수 있나요?","department":"인사","top_k":3,"score_threshold":0.35}
```

## 3. 카탈로그와 모델코드 검색

[sync_catalog](../src/recommend/service.py)는 1,000개 상품의 원래 `product_id`를 유지한다. `title`은 상품명으로도 사용할 수 있게 매핑하고 `specs`와 `reviews`의 원문을 메타데이터에 보존한다. 검색용 본문에는 상품명, 모델코드, 브랜드, 분류, 가격, 설명, 스펙, 리뷰를 함께 넣는다. 도메인의 문서 논리 ID에는 `product_` 접두어를 붙이고, 저장소가 DB의 컬렉션별 물리 ID로 변환한다.

동기화는 기존 상품 ID를 먼저 조회하고, 신규 ID만 100개씩 묶어 임베딩·적재한다. 같은 ID가 다시 들어오면 건너뛴다. 이 상품 동기화의 갱신 기준은 ID이며, 규정 문서의 본문 해시 비교와는 다르다.

다음 값은 교육용 카탈로그에 들어 있는 예시다.

| 항목 | 카탈로그의 값 |
| --- | --- |
| 원래 상품 ID | `SKU-0193-16ZD90SP` |
| 모델코드 | `16ZD90SP-KR0193` |
| 상품명 | LG전자 그램 프로 16 |
| 스펙 | 1.19kg, 코어 울트라7, RTX4070 8GB, 64GB, 512GB NVMe |
| 가격 | 1,500,000원 |

`tokenize()`는 모델코드를 소문자로 정규화하고 전체 코드 `16zd90sp-kr0193`와 구성 요소 `16zd90sp`, `kr0193`를 함께 보존한다. 전체 코드와 같은 라인업의 베이스 모델을 각각 검색할 수 있도록 하기 위해서다.

`hybrid_search()`는 카테고리 `$eq`와 최대 가격 `$lte` 조건으로 후보를 제한한 뒤, 두 검색 순위를 만든다. BM25는 입력 단어와 모델코드의 일치를 반영하고, 벡터 검색은 임베딩의 코사인 유사도로 의미가 가까운 상품을 찾는다. 두 점수의 척도가 다르므로 `weighted_rrf()`는 원점수 대신 순위를 결합한다.

BM25의 매칭 여부는 검색어와 문서의 토큰 교집합으로 판정한다. 필터 적용 후 문서가 적으면 일치 문서도 IDF 때문에 0점이나 음수가 될 수 있으므로, 점수 부호를 이유로 후보에서 제거하지 않는다. 매칭 문서 사이의 순위는 BM25 점수로 정한다. BM25 가중치가 0이면 희소 검색 인덱스를 만들지 않고, 벡터 가중치가 0이면 임베딩 검색을 호출하지 않는다.

```text
RRF(d) = 정규화된 BM25 가중치 / (60 + BM25 순위)
       + 정규화된 벡터 가중치 / (60 + 벡터 순위)
```

순위는 1부터 시작하며 해당 검색 목록에 없는 상품의 기여도는 0이다. 기본 가중치는 BM25 0.6, 벡터 0.4이고, `60`은 하위 순위의 점수가 급격히 작아지는 정도를 조절하는 상수다. `rerank_by_specs()`는 전체 결합 후보에서 모델코드 완전 일치, 베이스 모델 일치, 요청된 CPU·GPU·RAM 조건을 확인한다. 그 후 최종 개수를 제한하므로 한 검색기에만 등장한 완전 일치 모델도 후보 절단 전에 검증할 수 있다.

## 4. 개인화 추천의 두 단계 검증

[personalized](../src/recommend/service.py)는 [UserActivityLog](../src/recommend/schemas.py)의 최근 검색어, 클릭한 상품, 예산, 선호와 명시적 스펙을 함께 사용한다.

첫 LLM 호출은 `RewrittenQueryOutput`을 만든다. `keyword_query`에는 모델코드·브랜드·스펙을, `semantic_query`에는 용도·사용 맥락을 담아 각각 BM25와 벡터 검색에 보낸다. 이후 추천은 다음 두 단계를 거친다.

1. 코드가 예산·카테고리와 필수 CPU·GPU·RAM 조건을 검증하고 후보를 정렬한다. 사용자 질의는 `parse_query_requirements()`로, 실제 상품 원문은 `parse_specs()`로 따로 읽는다. 상품의 원문은 보존하며, 활동 로그의 명시적 `cpu`, `gpu`, `min_ram_gb`가 추론한 조건보다 우선한다.
2. LLM이 조건을 통과한 후보의 용도·리뷰 적합도를 비교해 `RerankOutput`으로 재정렬한다. 서비스는 후보에 실제 존재하는 상품 ID만 받아들이고 중복을 제거한다. 1줄 스펙은 원래 상품 정보에서 구성한다.

예를 들어 상품의 `RTX4070 8GB, 64GB`는 GPU 메모리 8GB와 시스템 RAM 64GB다. 사용자의 `RTX4070 64GB 노트북`은 GPU 모델 RTX4070과 RAM 64GB 조건으로 읽는다. `RTX4070 VRAM 8GB, RAM 64GB`처럼 GPU 메모리를 명시하면 해당 용량도 GPU 조건으로 검사한다. SSD·NVMe·저장공간으로 표시된 용량은 RAM 추론에서 제외한다. 이런 질의 해석은 검색 조건을 만드는 과정이며 상품 사양의 사실값은 카탈로그에서 가져온다.

다음 요청은 교육용 카탈로그에서 외부 미팅 용도와 최근 검색어의 GPU·RAM 조건을 함께 반영하는 예다. `min_ram_gb`와 `gpu`를 별도로 지정하지 않아 질의 조건을 읽는 경로를 거친다. 이 형태의 요청을 현재 버전에서 실행해 두 상품과 추천 사유를 확인했다. 상품 구성과 추천 문구는 검색 후보와 모델 응답에 따라 달라질 수 있다.

```json
{
  "query": "외부 미팅에 들고 다니며 도커와 로컬 LLM을 실행할 노트북을 추천해줘",
  "category": "노트북",
  "top_k": 2,
  "activity_log": {
    "recent_searches": ["16ZD90SP-KR0193", "RTX4070 64GB 노트북"],
    "clicked_product_ids": ["SKU-0193-16ZD90SP"],
    "budget": 1800000,
    "preferences": ["가벼운 무게", "도커 컨테이너와 로컬 LLM"]
  }
}
```

이 JSON을 `POST /v1/recommend/personalized`에 전달한다. 추천 사유가 실제 검색·클릭·선호·예산과 후보의 스펙 또는 리뷰를 연결하는지도 응답에서 확인할 수 있다.

## 5. 평가 지표와 회귀 결과 읽기

[평가 서비스](../src/evaluations/service.py)의 `load_dataset()`은 `exact_keyword`, `single_hop`, `multi_hop` 유형의 Golden QA를 읽고 정답이 참조하는 상품 ID가 카탈로그에 존재하는지 확인한다. `_collect_pipeline()`은 같은 질문으로 검색 문맥과 생성 답변을 수집한다. `vector_only`는 벡터 검색을 사용하고, `hybrid_rerank`는 하이브리드 검색과 스펙 재정렬을 사용한다. 두 모드 모두 같은 답변 생성 함수를 사용한다.

`_score_with_ragas()`는 수집한 질문·답변·문맥·정답을 HuggingFace `Dataset`으로 구성하고, LangChain LLM·임베딩 래퍼를 RAGAS에 전달하여 다음 네 지표를 측정한다.

Answer Relevancy는 답변에서 질문을 다시 생성하고 원질문과의 임베딩 유사도를 비교한다. 여기서는 역질문 생성에 답변만 전달하고, 한국어로 질문을 만들면서 모델코드와 비교 대상을 유지하도록 한다. 원질문·정답은 이 생성 단계에 제공하지 않는다. RAGAS의 코사인 유사도 계산과 `strictness=3`을 유지하며, 두 검색 모드에 동일한 평가 설정을 적용한다.

RAGAS import 직전에는 [ensure_ragas_vertexai_compat](../shared/core/ragas_compat.py)를 호출한다. 선택적 레거시 `langchain_community.chat_models.vertexai`가 정확히 없을 때만 클래스 존재 검사용 placeholder를 등록하고, 실제 모듈이나 이미 로드된 항목은 유지한다. 이는 RAGAS의 호환성 검사를 위한 처리이며 Vertex AI 제공자 구현은 포함하지 않는다.

| 지표 | 확인하는 품질 | 기본 진단 임계치 |
| --- | --- | --- |
| `context_precision` | 정답에 유용한 문서가 상위에 검색되었는가 | 0.7 |
| `context_recall` | 정답에 필요한 정보가 검색 문맥에 포함되었는가 | 0.7 |
| `faithfulness` | 생성한 답변의 진술이 검색 문맥으로 뒷받침되는가 | 0.8 |
| `answer_relevancy` | 답변이 질문과 관련되는가 | 0.7 |

`diagnose()`는 낮은 Recall을 `RETRIEVAL_FAILURE`, 낮은 Precision을 `LOW_PRECISION`, 낮은 Faithfulness를 `HALLUCINATION`, 낮은 Answer Relevancy를 `ANSWER_IRRELEVANCE`로 분류한다. 각 유형에는 토큰화·후보 수·필터·리랭킹·프롬프트를 점검하는 처방전이 연결된다. 이 진단은 측정 지표에 따른 점검 방향이며 오류 원인의 확정 판정은 아니다.

`raise_exceptions=False`로 일부 측정이 실패하더라도 다른 지표를 수집할 수 있게 한다. `normalize_metric()`은 NaN·무한대·범위 밖의 값을 `null`로 남긴다. 보고서에는 지표별 유효 샘플 수와 `metrics_complete`를 기록하고, 측정 누락이 있으면 `EVALUATION_INCOMPLETE`로 표시한다.

`compare_reports()`는 동일한 샘플·카탈로그·모델·추론 설정·임베딩 설정·검색 저장소 설정·`top_k`·RAGAS 버전의 실행만 비교한다. 공통 생성 프롬프트의 `generation_prompt_fingerprint`와 네 지표의 프롬프트·언어·strictness·seed 42를 담은 `evaluation_config` 및 지문도 같아야 한다. 따라서 생성·평가 지침이 다른 실행을 검색 방식만 다른 비교로 취급하지 않는다. 각 `improvement_delta`는 **개선 모드 점수 − 기준 모드 점수**다. 기본 회귀 조건은 다음 네 가지다.

- 두 실행의 모든 샘플에서 네 지표가 측정되었다.
- 각 지표의 하락 폭이 허용치 0.03 이하다.
- 개선 모드의 Precision·Recall·Relevancy는 0.7, Faithfulness는 0.8 이상의 실효 하한을 충족한다.
- 네 지표의 평균 개선 폭이 0.01 이상이다.

`regression_passed`는 위 조건을 실제 보고서 값으로 계산한 결과다. 조건이 모두 참일 때만 `true`가 된다. 각 지표의 실효 하한은 공통 하한과 해당 진단 임계치 중 큰 값이다. `thresholds.effective_metric_floors`, `checks`, `diagnoses`를 함께 확인한다.

실행 흐름은 `GET /v1/evaluations/dataset`으로 질문·정답을 확인하고, `POST /v1/evaluations/run`을 두 모드로 호출한 뒤 `POST /v1/evaluations/regression`으로 두 실행을 비교하는 순서다. 평가 점수와 개선 폭은 실행에서 얻은 값으로 해석하며, 코드가 존재한다는 사실만으로 점수 상승이나 회귀 통과를 가정하지 않는다.

[API 검증 스크립트](../scripts/verify_api.py)는 실행 중인 `/health`의 모델명을 먼저 확인한다. 기본 `--expected-model`은 `gpt-5-mini`이며, 다른 제공자·모델의 실행은 이름을 명시하여 구분한다. 추천 검증에는 GPU와 RAM 필드를 별도로 지정하지 않은 자연어 검색 이력도 사용하여 조건 추론 경로를 확인한다. 평가 검증은 두 모드 × 세 샘플 × 네 지표의 완료와 실제 회귀 통과 결과를 확인한다.

[오프라인 결과 검사](../scripts/validate_capture_results.py)는 저장된 HTTP 응답을 원본 카탈로그·Golden QA와 대조하고 지표 평균·개선 폭·회귀 조건을 다시 계산한다. `--check-images`를 사용하면 필수 JPEG 10개의 형식과 생성 시점도 검사한다. 이 단계는 서버·모델을 호출하지 않으며, 화면의 실제 내용은 이미지와 API 응답을 함께 검토한다.

현재 버전은 `gpt-5-mini`·`low`·PGVector와 같은 생성·평가 프롬프트 설정으로 두 검색 모드를 실행했다. 총 24개 지표가 측정되었고, 개선 모드의 평균은 Precision 0.8333, Recall 1.0000, Faithfulness 1.0000, Answer Relevancy 0.8954였다. 평균 개선 폭 약 +0.8072와 네 회귀 조건을 충족해 `regression_passed: true`를 확인했다. 이는 세 교육용 질문에 대한 실측이며, 상세 요청·응답 화면과 비교표는 [README의 실행 결과](../README.md)에 정리했다.
