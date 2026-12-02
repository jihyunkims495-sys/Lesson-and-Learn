# CH4 — RAG 통합 시스템 구축 및 정량 평가

FastAPI와 LangChain·PGVector로 사내 규정 챗봇, 하이브리드 상품 검색·추천, RAGAS 평가 API를 구성한 학습 프로젝트다. 규정의 증분 적재와 인용 출처 검증, 모델코드 검색, 활동 이력에 따른 추천, 동일 조건의 파이프라인 비교를 다룬다.

현재 버전을 `gpt-5-mini`, `reasoning_effort="low"`, PGVector 조합으로 실행해 서버 시작·HTTP 422·청킹·규정 및 상품 증분 적재·인용 답변·하이브리드 검색·개인화 추천·Golden QA 조회를 확인했다. RAGAS 두 모드의 총 24개 측정값을 결측 없이 얻었고, 회귀 검증은 **`regression_passed: true`**를 반환했다. 아래 기능 화면은 실제 Swagger UI에서 요청하고 직접 캡처한 결과다.

문서 교체는 트랜잭션으로 처리하며, 컬렉션마다 DB의 물리 ID를 분리해 같은 논리 ID의 문서도 독립적으로 관리한다. BM25의 0점·음수 점수와 질의의 GPU·RAM 조건을 검증하고, 제공자와 저장소는 공통 인터페이스로 교체할 수 있다.

## 실행 방법

Python 3.13과 uv를 사용한다. 기본 조합은 OpenAI와 PGVector이며 Docker Compose로 PostgreSQL을 실행한다. 다음 명령은 이 프로젝트 디렉터리에서 PowerShell 7로 실행한다.

```powershell
uv sync --frozen
docker compose -p ch4-rag up -d
$env:OPENAI_API_KEY = Read-Host 'OPENAI_API_KEY' -MaskInput
uv run uvicorn src.main:app --host 127.0.0.1 --port 8014
```

기본 설정은 `gpt-5-mini`, `reasoning_effort="low"`, `text-embedding-3-small`이며 PostgreSQL 포트는 5544다. 서버 시작 후 [Swagger UI](http://127.0.0.1:8014/docs)에서 요청 형식을 확인하고, [상태 확인 API](http://127.0.0.1:8014/health)로 준비 상태를 조회할 수 있다.

### 제공자와 저장소 전환

도메인 서비스는 공통 팩토리와 `DocumentRepository` Protocol을 사용한다. 다음 환경변수로 구현을 선택하며, 설정을 바꾸면 서버를 재시작한다.

| 환경변수 | 선택값·역할 | 기본값 |
| --- | --- | --- |
| `LLM_PROVIDER` | `openai` 또는 `ollama` | `openai` |
| `LLM_MODEL` | 선택한 제공자의 채팅 모델 | `gpt-5-mini` |
| `REASONING_EFFORT` | OpenAI 모델의 추론 설정 | `low` |
| `OLLAMA_BASE_URL` | Ollama 서버 주소 | `http://127.0.0.1:11434` |
| `EMBEDDING_PROVIDER` | `openai` 또는 `ollama` | `openai` |
| `EMBEDDING_MODEL` | 선택한 제공자의 임베딩 모델 | `text-embedding-3-small` |
| `VECTOR_BACKEND` | `pgvector` 또는 `memory` | `pgvector` |
| `DATABASE_URL` | PostgreSQL 연결 설정 | Compose의 PostgreSQL 사용 |

다음은 LLM을 Ollama로, 저장소를 메모리로 바꾸고 임베딩은 OpenAI를 사용하는 예다. Ollama에 지정한 채팅 모델이 준비되어 있어야 한다.

```powershell
$env:LLM_PROVIDER = 'ollama'
$env:LLM_MODEL = 'coolsoon/kanana-1.5-8b:latest'
$env:OLLAMA_BASE_URL = 'http://127.0.0.1:11434'
$env:VECTOR_BACKEND = 'memory'
$env:EMBEDDING_PROVIDER = 'openai'
$env:EMBEDDING_MODEL = 'text-embedding-3-small'
$env:OPENAI_API_KEY = Read-Host 'OPENAI_API_KEY' -MaskInput
uv run uvicorn src.main:app --host 127.0.0.1 --port 8014
```

`EMBEDDING_PROVIDER=ollama`도 지원하며, 이때는 `EMBEDDING_MODEL`에 임베딩을 지원하는 Ollama 모델을 지정한다. 메모리 백엔드는 프로세스별로 데이터를 보관하므로 서버를 재시작하면 다시 인덱싱해야 한다. 두 백엔드는 같은 메타데이터 필터·코사인 관련도·유사도 임계치 계약을 제공한다.

Ollama 팩토리의 `ChatOllama` 생성과 작은 스키마를 이용한 구조화 응답 연결을 확인했고, 메모리 백엔드로 서버 준비 상태와 규정 4개 적재까지 확인했다. 근거와 인용을 포함한 전체 규정 답변·추천·RAGAS 검증은 별도로 진행해야 한다.

## API와 검증 상태

표의 현재 버전 통합 실행은 기본 `gpt-5-mini`·PGVector 조합을 기준으로 한다.

| 메서드 | 엔드포인트 | 동작 | 현재 버전 통합 실행 |
| --- | --- | --- | --- |
| POST | `/v1/chatbot/chunks/preview` | 작은 청크·큰 청크의 개수와 샘플 비교 | 확인 |
| POST | `/v1/chatbot/documents/index` | SHA-256 해시 비교와 변경·이전 청크의 원자적 교체 | 확인 |
| POST | `/v1/chatbot/ask` | 부서·유사도 필터와 실제 인용 출처를 반영한 답변 | 확인 |
| POST | `/v1/recommend/catalog/sync` | 100건 단위 상품 증분 적재 | 확인 |
| POST | `/v1/recommend/search/hybrid` | BM25·벡터 검색·가중 RRF와 모델코드 재정렬 | 확인 |
| POST | `/v1/recommend/personalized` | 활동 이력 기반 질의 변환·스펙 검증·추천 재정렬 | 확인 |
| GET | `/v1/evaluations/dataset` | 카탈로그 기반 Golden QA와 평가셋 식별값 조회 | 확인 |
| POST | `/v1/evaluations/run` | 선택한 검색 모드의 RAGAS 네 지표 측정 | 확인 |
| POST | `/v1/evaluations/regression` | 동일 조건의 기준·개선 실행 비교 | 확인 |

`APIResponse`는 성공 시 `success`, `data`, 오류 시 `error.code`, `error.message`, `error.details`를 반환한다. 입력 검증 실패는 HTTP 422, 비즈니스 오류와 시스템 오류도 같은 응답 구조를 사용한다.

## 현재 구현의 주요 동작

- 규정 교체는 새 임베딩을 준비한 뒤 새 청크 적재와 이전 청크 삭제를 하나의 DB 트랜잭션으로 처리한다. 실패하면 둘 다 롤백한다. 메모리 저장소는 완성된 변경 상태를 잠금 안에서 교체한다.
- PGVector의 물리 ID에는 컬렉션 이름의 SHA-256 이름 공간을 붙인다. 저장소 조회에서는 원래 논리 ID를 반환하므로, 다른 컬렉션에 같은 ID가 있어도 한쪽의 변경·삭제가 다른 쪽에 영향을 주지 않는다. API의 상품 ID와 청크 메타데이터는 유지한다.
- 챗봇의 구조화 출력 파싱 실패와 인용 번호 불일치는 근거 부족 안내와 빈 출처로 처리한다.
- BM25는 점수 부호로 매칭 여부를 판단하지 않는다. 검색어와 문서 토큰의 교집합이 있으면 0점·음수 점수도 순위에 포함하고, 가중치가 0인 검색기는 호출하지 않는다.
- `parse_query_requirements()`는 질의 조건을 상품 원문 사양과 분리한다. `RTX4070 64GB 노트북`은 GPU 모델 RTX4070과 RAM 64GB로 읽고, `VRAM`·`GPU 메모리`로 명시한 용량은 GPU 조건으로 검사한다. 저장장치 용량은 RAM 추론에서 제외한다.

## 현재 버전 실행 결과

2026-12-02에 `gpt-5-mini`·`low`·PGVector로 실행한 결과다. 서버 시작 로그와 실제 Swagger UI의 요청·응답을 포함한다.

### 서버 시작과 입력 검증

`lifespan`에서 샘플 규정 준비와 규정·상품 컬렉션 초기화를 확인했다. 컬렉션은 코사인 거리와 JSONB 메타데이터를 사용한다. 빈 질문을 전송하면 HTTP 422와 `VALIDATION_ERROR` 표준 응답을 반환한다.

![서버 lifespan의 규정 준비와 PGVector 컬렉션 초기화 로그](docs/images/00-startup.jpg)

![현재 모델 gpt-5-mini와 PGVector 준비 상태의 Swagger 응답](docs/images/00-health.jpg)

![빈 질문에 대한 HTTP 422 표준 오류 응답](docs/images/01-core.jpg)

### 청크 크기 비교

`small_chunk_size=120`, `large_chunk_size=400`, `chunk_overlap=20`으로 같은 규정 텍스트를 나누었을 때 각각 10개와 2개 청크를 확인했다. 분할은 문단·줄바꿈·문장·공백 순서의 구분자를 사용한다.

![작은 청크와 큰 청크의 개수 및 본문 비교](docs/images/02-chunks.jpg)

### 규정 증분 인덱싱

첫 호출에서 규정 청크 4개를 적재했다. 같은 요청을 두 번째로 보내면 `indexed_chunks=0`, `skipped_chunks=4`를 반환했다. 기존 해시와 메타데이터를 먼저 비교하므로 미변경 청크는 임베딩을 다시 호출하지 않는다.

![규정 첫 호출의 청크 4개 적재 결과](docs/images/03-policy-index-first.jpg)

![규정 두 번째 호출의 청크 4개 스킵 결과](docs/images/03-policy-index.jpg)

### 규정 질의응답과 출처

인사 부서 규정으로 재택근무 가능 횟수와 신청 기한을 질문했다. 답변은 주 2회, 전날 오후 3시까지 신청하고 팀장 승인이 필요하다는 내용을 실제 사용한 출처 `[1]`에 연결했다. 존재하지 않는 부서로 검색하면 빈 출처와 근거 부족 안내를 반환했다.

![인사 부서 필터를 적용한 gpt-5-mini의 실제 인용 답변](docs/images/04-policy-answer.jpg)

![존재하지 않는 부서의 빈 출처와 근거 부족 응답](docs/images/04-policy-abstention.jpg)

### 카탈로그 배치 적재

1,000개 상품을 100개씩 10개 배치로 적재했다. 두 번째 호출에서는 `indexed_products=0`, `skipped_products=1000`, `batch_count=0`을 확인했다.

![카탈로그 첫 호출의 1,000건·10개 배치 적재 결과](docs/images/05-catalog-first.jpg)

![카탈로그 두 번째 호출의 1,000건 중복 스킵 결과](docs/images/05-catalog.jpg)

### 모델코드 하이브리드 검색

`16ZD90SP-KR0193 코어 울트라7 RTX4070 64GB`를 검색하면서 카테고리 `노트북`, 최대 가격 `1800000`을 적용했다. 결과 1위는 모델코드 `16ZD90SP-KR0193`, 상품 ID `SKU-0193-16ZD90SP`였다.

전체 모델코드와 하이픈으로 나눈 토큰을 함께 검색하고, BM25·벡터 순위를 기본 가중치 0.6·0.4의 RRF로 결합했다. 토큰 일치 문서의 0점·음수 BM25 점수도 보존하고, 결합 후보에서 모델코드·CPU·GPU·RAM 조건을 확인한 뒤 최종 개수를 제한한다.

후보가 하나뿐인 실제 PGVector 검색도 확인했다. 오디오 카테고리와 최대 가격 149,000원으로 후보를 제한한 뒤 `bm25_weight=1`, `vector_weight=0`으로 `WH-1000XM5-KR0349`를 검색하면 해당 모델이 1위로 반환된다. 작은 후보군의 BM25 점수 부호 때문에 일치 상품이 사라지는 경우를 확인하는 실행이다.

![예산과 카테고리 조건을 적용한 모델코드 검색 1위 결과](docs/images/06-hybrid.jpg)

### 개인화 추천

최근 검색·클릭 상품과 외부 미팅·도커·로컬 LLM 사용 선호를 반영했다. 요청에 `min_ram_gb`와 `gpu`를 별도로 지정하지 않고 최근 검색어 `RTX4070 64GB 노트북`을 사용했다. 예산 180만원 안에서 GPU RTX4070·RAM 64GB 조건을 추론·검증해 2개 상품을 반환했다. 1위는 `16ZD90SP-KR0193` 150만원, 2위는 `21KC004LKR-KR0113` 148만원이며, 원문 1줄 스펙과 활동 이력을 연결한 추천 사유를 포함했다.

![활동 이력에 따른 질의 변환과 필수 조건을 통과한 개인화 추천](docs/images/07-personalized.jpg)

### Golden QA 조회

`exact_keyword`, `single_hop`, `multi_hop` 유형의 3개 샘플을 조회했다. 정답이 참조하는 상품 ID가 카탈로그에 존재하는지 검증하며, 두 파이프라인이 같은 평가셋을 사용했는지 식별값으로 비교한다.

![세 가지 질의 유형의 Golden QA 조회 결과](docs/images/08-dataset.jpg)

### RAGAS 정량 평가와 회귀 검증

같은 Golden QA 3개, `top_k=3`, `gpt-5-mini`·`low`, 동일 임베딩·생성 프롬프트·평가 설정으로 두 모드를 실행했다. 각 모드에서 3개 샘플 × 4개 지표가 모두 측정되어 총 24개 값에 결측이 없었다. Baseline에서는 `RETRIEVAL_FAILURE`가 진단됐다. 아래 표는 실제 측정값과 개선 폭을 소수점 넷째 자리로 반올림한 값이다.

| 지표 | vector_only | hybrid_rerank | 개선 폭 |
| --- | ---: | ---: | ---: |
| `context_precision` | 0.3333 | 0.8333 | +0.5000 |
| `context_recall` | 0.0000 | 1.0000 | +1.0000 |
| `faithfulness` | 0.1667 | 1.0000 | +0.8333 |
| `answer_relevancy` | 0.0000 | 0.8954 | +0.8954 |

평균 개선 폭은 약 **+0.8072**다. 지표별 하락 허용치 0.03, 실효 하한 Precision·Recall·Relevancy 0.7 및 Faithfulness 0.8, 평균 개선 폭 0.01, 모든 지표 측정 완료 조건을 검사한 결과 네 검사 모두 `true`였고 `regression_passed: true`를 확인했다. 생성 프롬프트와 네 지표의 평가 프롬프트·언어·strictness·seed 설정의 지문도 두 실행에서 동일했다.

이 수치는 3개 교육용 질문을 사용한 이번 실행의 결과이며, 대규모 서비스의 일반적인 성능을 입증하는 결과는 아니다. 같은 설정에서도 모델 응답과 평가 판단에 따라 재실행 점수는 달라질 수 있다.

![RAGAS 기준 모드의 실제 네 지표와 실패 원인 진단](docs/images/09-evaluation.jpg)

![RAGAS 개선 모드의 실제 네 지표와 PASS 진단](docs/images/09-evaluation-improved.jpg)

![동일 조건의 두 파이프라인을 비교한 회귀 검증 통과 결과](docs/images/10-regression.jpg)

![네 지표의 실제 개선 폭과 평균 개선 폭](docs/images/10-regression-delta.jpg)

## 테스트와 재실행

자동 테스트 **144개 통과**, Ruff 정적 검사와 포맷 검사를 확인했다. 테스트는 해시·중복 적재·원자적 문서 교체·파싱 실패·인용 매핑, 0점·음수 BM25 매칭·비활성 검색 분기·모델코드·GPU/RAM 조건, 제공자·저장소 전환, 평가 결측·진단·회귀 계산을 검사한다. 실제 PostgreSQL에서 문서 교체 실패 시 롤백과 두 컬렉션의 같은 ID에 대한 독립적인 갱신·삭제도 확인했다. 외부 API를 대체한 테스트와 실제 LLM 통합 실행은 별도로 확인한다.

```powershell
$env:RUN_DB_TESTS = '1'
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

위 테스트 명령은 Compose의 PostgreSQL이 실행 중인 상태에서 사용한다. `RUN_DB_TESTS`를 지정하지 않으면 실제 DB 롤백 검사만 건너뛴다.

서버를 실행한 상태에서 공통 기반과 적재 동작만 재확인하려면 다음 명령을 사용한다.

검증 스크립트는 먼저 `/health`의 모델명이 `--expected-model`과 같은지 확인한다. 기본 검증 대상은 `gpt-5-mini`이며, 모델이 다르면 기능 호출에 앞서 중단한다. 다른 모델을 검증할 때는 `--expected-model 'coolsoon/kanana-1.5-8b:latest'`처럼 대상을 명시한다.

```powershell
uv run python scripts/verify_api.py --stage core
```

챗봇 답변과 개인화 추천을 포함한 기능 확인은 `--stage all`로 실행한다. 문서·상품이 이미 적재되어 있으면 적재 단계는 기존 항목을 건너뛴다. OpenAI를 선택한 임베딩·답변 생성에는 API 사용량에 따른 비용이 발생한다.

```powershell
uv run python scripts/verify_api.py --stage all
```

RAGAS 평가는 별도 `evaluate` 단계로 실행한다. 두 검색 모드에서 각각 3개 샘플의 답변을 생성하고 네 지표를 측정하므로 추가 API 비용과 시간이 필요하다. 스크립트는 총 24개 측정값의 완료 여부와 지정한 생성 모델, `regression_passed: true`를 확인한다.

```powershell
uv run python scripts/verify_api.py --stage evaluate
```

API 실행으로 응답을 저장한 뒤에는 [오프라인 결과 검사](scripts/validate_capture_results.py)를 실행할 수 있다. 서버와 모델을 다시 호출하지 않고 15개 HTTP 응답, 24개 지표, 원본 카탈로그·Golden QA, 회귀 개선 폭과 통과 조건을 대조한다. `--check-images`는 필수 JPEG 10개의 형식과 실행 시점에 맞는 생성 여부도 검사한다. 이미지의 실제 표시 내용은 화면과 응답을 함께 확인한다.

```powershell
uv run python scripts/validate_capture_results.py --check-images
```

이번 실행 응답과 필수 이미지에 대한 오프라인 검사도 **15개 응답·177개 검사 통과**를 확인했다.

## 평가 결과의 해석

평가 모드는 벡터 검색의 `vector_only`와 하이브리드 검색·스펙 재정렬의 `hybrid_rerank`다. RAGAS는 `context_precision`, `context_recall`, `faithfulness`, `answer_relevancy`를 측정한다. 낮은 지표는 검색 누락·낮은 정밀도·근거 없는 답변·질문과의 관련성 부족으로 진단하고 처방전을 제공한다.

한국어 질문을 평가하는 Answer Relevancy의 역질문은 답변만 입력받아 한국어로 생성하며, 답변의 모델코드와 비교 대상을 보존하도록 지정한다. 원질문이나 정답을 역질문 생성에 제공하지 않으며, RAGAS의 코사인 유사도 계산과 `strictness=3`은 유지한다. 두 검색 모드에 같은 공통 생성 프롬프트와 평가 프롬프트를 사용하고, 네 지표의 프롬프트·언어·strictness·seed 42를 식별값과 함께 보고서에 기록한다. 생성 또는 평가 프롬프트가 다른 실행은 회귀 비교를 거절한다.

RAGAS를 불러오기 전에 [조건부 호환 처리](shared/core/ragas_compat.py)를 적용한다. `ensure_ragas_vertexai_compat()`는 선택적 레거시 Vertex 모듈이 없을 때만 RAGAS의 클래스 존재 검사를 위한 placeholder를 추가한다. 실제 모듈이 있으면 유지하며, 다른 의존성 오류를 숨기지 않는다.

`improvement_delta`는 각 지표의 **개선 모드 점수 − 기준 모드 점수**다. 기본 회귀 조건은 모든 지표 측정 완료, 지표별 하락 허용치 0.03, 개선 점수 하한은 Precision·Recall·Relevancy 0.7 및 Faithfulness 0.8, 평균 개선 폭 0.01이다. `regression_passed`는 이 조건들을 실제 측정값으로 계산한다. NaN이나 측정 실패는 결측값으로 남기며, 결측이 있으면 회귀를 통과시키지 않는다. 모델·평가셋·추론 설정·임베딩 설정·생성 및 평가 프롬프트가 다른 보고서는 비교를 거절한다.

## 코드와 데이터 읽기

요청부터 저장·검색·생성·평가까지의 흐름과 주요 함수는 [코드 흐름 따라가기](docs/walkthrough.md)에 정리했다.

상품은 [rag_practice의 교육용 카탈로그](https://github.com/yonggyo1125/rag_practice/blob/main/rag-enterprise-api/data/korean_products.json) 1,000건을 사용한다. 원래 상품 ID·모델코드·제목·스펙을 유지했으며, 사양 조합과 가격은 학습용 데이터다. Golden QA는 이 카탈로그의 상품 정보를 바탕으로 구성했고, 사내 규정은 검색·인용 기능을 연습하기 위한 예제다.
