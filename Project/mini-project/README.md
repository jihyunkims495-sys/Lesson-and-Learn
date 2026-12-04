# Voice Desk · 음성 비즈니스 메일 에이전트

Gemini가 음성 메모를 직접 분석해 수신자, 업무 용건과 마감 기한을 추출하고 비즈니스 메일을 작성합니다. LangGraph가 주소록 동기화, 품질 검수, 최대 2회의 초안 보완을 수행하며 PostgreSQL에 단계별 상태를 저장합니다. FastAPI와 Jinja2 화면에서 파일 업로드, 수정 전후의 초안, 점수·피드백과 이력을 확인합니다.

발송 노드는 수신자·제목·본문을 콘솔에 기록하는 시뮬레이션입니다. 실제 이메일 서비스는 연결하지 않습니다. 새 연락처에 이메일이 없으면 시연용 `example.com` 주소를 생성합니다.

## 실행

Python 3.13, uv, Docker가 필요합니다. 음성 분석에는 AI Studio에서 발급한 `GEMINI_API_KEY`, 검수·보완에는 `OPENAI_API_KEY`, PostgreSQL 연결에는 `DATABASE_URL`과 `POSTGRES_PASSWORD`를 설정합니다. 음성 요청 모델은 `gemini-3.6-flash`, 검수·보완 모델은 `gpt-4.1-mini`이며 `GEMINI_AUDIO_MODEL`, `OPENAI_TEXT_MODEL`로 변경할 수 있습니다. 공급자 쿼터와 요금제에 따라 API 비용이 발생할 수 있습니다.

저장소를 복제한 뒤 프로젝트 디렉터리에서 초기 설정을 실행합니다. Gemini와 OpenAI 키는 화면에 표시하지 않는 입력 창으로 받고, PostgreSQL 연결 설정은 자동으로 구성합니다. 이미 설정된 값은 유지합니다.

```powershell
powershell -ExecutionPolicy Bypass -File scripts/setup.ps1
```

Gemini 키만 변경할 때는 다음 명령을 사용할 수 있습니다.

```powershell
powershell -ExecutionPolicy Bypass -File scripts/configure-gemini.ps1
```

프로젝트 디렉터리에서 실행합니다.

```powershell
powershell -ExecutionPolicy Bypass -File scripts/start.ps1
```

실행기는 의존성을 설치하고 프로젝트 전용 PostgreSQL을 시작한 뒤 포트 `8015`에서 앱을 실행합니다. Windows에서 psycopg의 비동기 연결을 지원하도록 Selector 이벤트 루프를 사용합니다. 브라우저에서 루프백 주소의 `8015` 포트로 접속하고, API 문서는 `/docs`에서 확인합니다. 로컬 단일 사용자 실습을 위한 앱이며 인증 기능은 포함하지 않습니다.

PostgreSQL은 포트 `5545`와 전용 볼륨을 사용합니다. 종료하려면 서버 터미널에서 `Ctrl+C`를 누르고 Docker Compose의 `stop` 명령으로 DB를 중지합니다.

## 사용 흐름

1. 수신자와 업무 용건을 말한 WAV 또는 MP3 파일을 선택합니다. 파일 크기는 최대 10 MB입니다.
2. 실행 ID를 확인하고 **메일 만들기**를 누릅니다.
3. 수신자, 제목, 본문, 기한과 **자가 수정 과정**을 확인합니다. 각 회차의 초안·점수·피드백·분기 이유가 함께 표시됩니다.
4. **이력 불러오기**로 저장된 상태와 최근 체크포인트를 조회합니다.
5. **새 실행 ID** 버튼으로 별도의 실행을 시작합니다. 같은 ID를 재사용해도 새 메일의 초안·점수·보완 횟수는 초기화됩니다.

마감 기한이 음성에 없으면 임의로 추가하지 않도록 모델에 지시합니다. 상대 날짜는 음성 표현을 유지합니다. 모델의 사실 보존은 입력과 응답에 따라 달라질 수 있으므로 전사 원문과 결과를 함께 확인할 수 있습니다.

Windows 음성 합성으로 예제 음성을 만들 수 있습니다.

```powershell
powershell -ExecutionPolicy Bypass -File scripts/generate-demo-audio.ps1
```

이 예제는 Alex에게 금요일 오후 3시까지 예산 제안서 검토와 완료 확인을 요청하는 영어 문장입니다. `Microsoft Zira Desktop` 음성이 설치된 Windows에서 사용할 수 있습니다.

## API

| 메서드 | 경로 | 역할 |
| --- | --- | --- |
| POST | `/v1/voice-mail/upload` | multipart `file`을 저장하고 `audio_path` 반환 |
| POST | `/v1/voice-mail/process` | `audio_path`, `thread_id`로 그래프 비동기 실행 |
| GET | `/v1/voice-mail/{thread_id}/history` | 최신 상태와 최근 체크포인트 조회 |
| GET | `/health` | 앱 상태와 콘솔 발송 모드 확인 |

처리 요청 예시입니다. `audio_path`에는 업로드 응답의 이름을 사용합니다.

```json
{
  "audio_path": "returned-upload-name.wav",
  "thread_id": "mail-demo-01"
}
```

주요 응답 상태는 다음과 같습니다.

| 값 | 의미 |
| --- | --- |
| `simulated_sent` | 품질 4점 이상으로 콘솔 발송 완료 |
| `simulated_sent_at_limit` | 최대 2회 보완 후 콘솔 발송 완료. 품질 통과를 의미하지 않음 |
| `failed` | 모델 분석·검수 또는 처리 중 실패 |

잘못된 형식·경로는 `422`, 크기 초과는 `413`, 이력 없음은 `404`, 같은 실행 ID 처리 중 중복 요청은 `409`, 모델 처리 실패는 `502`로 응답합니다. Gemini 키가 준비되지 않았으면 모델 호출 전에 `503`을 반환합니다. 음성 파일 경로와 외부 서비스 오류 원문은 응답에 노출하지 않습니다.

## 구현 구조

```mermaid
flowchart TD
    START --> A[오디오 분석·엔티티 추출]
    A --> B[주소록 조회·자동 동기화]
    B --> C[비즈니스 품질 검수]
    C -->|4점 이상 또는 보완 2회| E[콘솔 발송]
    C -->|4점 미만이고 보완 2회 미만| D[초안 보완]
    D --> C
    E --> END
```

오디오 바이너리는 `init_chat_model`의 `google_genai` 공급자로 만든 Gemini 모델에 base64·MIME 유형을 포함한 오디오 블록으로 직접 전달합니다. 전사용 별도 API를 거치지 않습니다. 추출·검수·보완 결과는 Pydantic으로 검증합니다. `AsyncPostgresSaver`는 FastAPI lifespan에서 초기화하며 각 단계의 상태를 저장합니다. 주소록은 별도 테이블에서 이름을 정규화해 조회하고, 음성에 명시된 이메일로 갱신합니다.

검수 회차마다 평가한 제목·본문과 피드백을 복사해 보관합니다. `refine`은 보완 후 재검수, `pass`는 품질 기준 통과, `limit`은 보완 한도 도달을 나타냅니다. 첫 검수에서 통과한 실행과 실제 수정 루프가 발생한 실행을 구분해 표시합니다.

검수 모델에는 원문의 사실과 현재 초안을 전달하고, 보완 모델에는 이번 검수의 피드백을 함께 전달합니다. 이전 피드백이 현재 초안의 평가에 섞이는 것을 방지합니다.

| 구성 | 코드 |
| --- | --- |
| 상태·검증 스키마 | [schemas.py](app/schemas.py) |
| 5개 노드·조건부 분기 | [graph.py](app/graph.py) |
| 네이티브 오디오·검수·보완 모델 | [llm.py](app/llm.py) |
| 주소록 저장 | [contacts.py](app/contacts.py) |
| REST API·lifespan·화면 연결 | [main.py](app/main.py) |

## 검증

```powershell
uv run pytest
uv run ruff check app scripts tests
uv run ruff format --check app scripts tests
```

기본 테스트는 모델을 테스트용 구현으로 교체해 분기·보완 한도·주소록·상태 초기화·오류·HTTP 입력을 확인합니다. 전용 PostgreSQL의 연결을 끊고 다시 열었을 때 체크포인트와 주소록이 유지되는 검증은 다음과 같이 실행합니다.

```powershell
$env:RUN_POSTGRES_TESTS = '1'
uv run pytest -m postgres
```

기본 테스트 58개와 PostgreSQL 통합 테스트 2개, 총 60개가 통과했습니다. 통합 테스트는 별도 스키마에서 실행해 앱의 주소록과 체크포인트를 구분합니다.

앱 실행 후 실제 모델을 사용하는 예제 검증은 명시적으로 실행합니다.

```powershell
uv run python scripts/smoke_live.py --live
```

Gemini 3.6 Flash로 예제 음성 1건을 실제 처리했습니다. 요청·응답 모델명이 모두 `gemini-3.6-flash`임을 확인했고, 수신자 `alex@example.com`, 기한 `Friday at 3 p.m.`, 검수 5점과 체크포인트 6개가 저장됐습니다. 첫 검수에서 통과해 보완 횟수는 0회입니다. 이 결과는 해당 예제의 연결 검증이며 다양한 음성의 인식 정확도나 메일 품질 전체를 평가한 결과는 아닙니다.

앱을 실제로 종료하고 다시 시작한 뒤에도 동일한 실행 ID, 메일 본문과 체크포인트 6개가 복원되는 것을 확인했습니다.

자가 수정 순환을 확인하려면 준비된 미완성 초안으로 실제 검수·보완 모델을 실행할 수 있습니다.

```powershell
uv run python -m scripts.demo_self_correction --live
```

이 시연은 가상의 요청과 부족한 초안을 입력으로 사용하며 음성 인식 단계는 평가하지 않습니다. 검수 점수와 수정 횟수는 실제 모델 결과를 사용합니다. 화면에서는 **준비된 초안 예제**로 구분하며, 반환된 실행 ID로 이력을 불러오면 초안·피드백·수정·재평가를 순서대로 확인할 수 있습니다.

실제 검수·보완 시연에서 점수가 `3 → 3 → 4`로 변하며 두 번의 보완을 거쳐 완료되는 것을 확인했습니다. 기한과 완료 확인 요청, 공손한 표현이 부족했던 최초 초안에 피드백이 반영되었습니다. 이는 준비된 예제의 수정 루프 검증이며 다양한 메일의 품질 전체를 보장하지 않습니다.

추가 검증에서는 실제 음성 3건으로 신규 연락처 등록, 이메일 생략 시 기존 주소 조회, 명시된 새 주소 갱신을 확인했습니다. 같은 실행 ID를 다시 사용해도 이전 기한이 남지 않았으며, 과거 실행의 주소록 스냅샷도 보존됐습니다. 준비된 초안의 검수·보완 재검증에서는 `2 → 5`점으로 한 번 보완 후 통과했습니다.
