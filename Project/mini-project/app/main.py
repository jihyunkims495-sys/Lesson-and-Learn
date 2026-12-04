"""Local FastAPI service, Jinja2 workspace, and asynchronous checkpoint history."""

import asyncio
import logging
import wave
from contextlib import AsyncExitStack, asynccontextmanager
from io import BytesIO
from pathlib import Path
from typing import Annotated
from uuid import uuid4

from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import ROOT, Settings
from app.contacts import PostgresContacts
from app.graph import build_graph, initial_state
from app.llm import GeminiAudioMailModel
from app.schemas import ProcessRequest

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpx2").setLevel(logging.WARNING)


def validate_audio(data: bytes, suffix: str) -> None:
    if suffix == ".wav" and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        try:
            with wave.open(BytesIO(data)) as audio:
                expected = audio.getnframes() * audio.getnchannels() * audio.getsampwidth()
                if (
                    audio.getcomptype() == "NONE"
                    and audio.getnchannels() in {1, 2}
                    and audio.getframerate() > 0
                    and expected > 0
                    and len(audio.readframes(audio.getnframes())) == expected
                ):
                    return
        except (wave.Error, EOFError):
            pass
    if suffix == ".mp3" and len(data) >= 128:
        offset = 0
        if data[:3] == b"ID3":
            if len(data) < 10 or any(value & 128 for value in data[6:10]):
                raise HTTPException(422, "MP3 파일의 태그가 손상되었습니다.")
            offset = 10 + sum(value << shift for value, shift in zip(data[6:10], (21, 14, 7, 0)))
            if data[5] & 16:
                offset += 10
        header = data[offset : offset + 4]
        if len(header) == 4:
            version = (header[1] >> 3) & 3
            bitrate_index = header[2] >> 4
            rate_index = (header[2] >> 2) & 3
            if (
                header[0] == 255
                and header[1] & 224 == 224
                and version != 1
                and (header[1] >> 1) & 3 == 1
                and 0 < bitrate_index < 15
                and rate_index != 3
            ):
                bitrates = (
                    (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
                    if version == 3
                    else (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
                )
                rate = (44100, 48000, 32000)[rate_index] // {3: 1, 2: 2, 0: 4}[version]
                frame_size = (144 if version == 3 else 72) * bitrates[bitrate_index] * 1000 // rate
                frame_size += (header[2] >> 1) & 1
                if len(data) - offset >= frame_size:
                    return
    raise HTTPException(422, "WAV 또는 MP3 형식의 유효한 음성 파일을 선택해 주세요.")


def resolve_audio(settings: Settings, path: str) -> Path:
    root = settings.upload_dir.resolve()
    candidate = Path(path)
    if not candidate.is_absolute():
        candidate = root / candidate
    candidate = candidate.resolve()
    if not candidate.is_relative_to(root) or candidate == root:
        raise HTTPException(422, "음성 파일은 업로드 폴더 안에 있어야 합니다.")
    if candidate.suffix.lower() not in {".wav", ".mp3"}:
        raise HTTPException(422, "WAV 또는 MP3 파일만 처리할 수 있습니다.")
    if not candidate.is_file():
        raise HTTPException(404, "음성 파일을 찾지 못했습니다. 먼저 업로드해 주세요.")
    if candidate.stat().st_size > settings.max_audio_bytes:
        raise HTTPException(413, "음성 파일은 10 MB 이하여야 합니다.")
    return candidate


def public_state(values: dict) -> dict:
    return {key: value for key, value in values.items() if key != "audio_path"}


def create_app(settings: Settings | None = None, *, graph=None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        settings.upload_dir.mkdir(parents=True, exist_ok=True)
        application.state.locks = {}
        if graph is not None:
            application.state.graph = graph
            yield
            return
        if not settings.openai_api_key.get_secret_value():
            raise RuntimeError("OPENAI_API_KEY is required.")
        if not settings.database_url.get_secret_value():
            raise RuntimeError("DATABASE_URL is required.")
        async with AsyncExitStack() as stack:
            pool = await stack.enter_async_context(
                AsyncConnectionPool(
                    settings.database_url.get_secret_value(),
                    min_size=1,
                    max_size=5,
                    kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
                    open=False,
                )
            )
            await pool.wait(timeout=10)
            contacts = PostgresContacts(pool)
            await contacts.setup()
            checkpointer = await stack.enter_async_context(
                AsyncPostgresSaver.from_conn_string(settings.database_url.get_secret_value())
            )
            await checkpointer.setup()
            model = GeminiAudioMailModel(
                gemini_api_key=settings.gemini_api_key.get_secret_value(),
                openai_api_key=settings.openai_api_key.get_secret_value(),
                audio_model=settings.gemini_audio_model,
                text_model=settings.openai_text_model,
            )
            application.state.graph = build_graph(model, contacts, checkpointer)
            yield

    application = FastAPI(title="Voice Mail Agent", version="0.1.0", lifespan=lifespan)
    application.mount("/static", StaticFiles(directory=ROOT / "app" / "static"), name="static")
    templates = Jinja2Templates(directory=ROOT / "app" / "templates")

    @application.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def home(request: Request):
        return templates.TemplateResponse(request=request, name="index.html", context={})

    @application.get("/health")
    async def health():
        return {
            "status": "ok",
            "delivery_mode": "console_simulation",
            "audio_provider": "google_genai",
            "audio_model": settings.gemini_audio_model,
            "audio_ready": bool(settings.gemini_api_key.get_secret_value()),
        }

    @application.post("/v1/voice-mail/upload", status_code=201)
    async def upload(file: Annotated[UploadFile, File()]):
        suffix = Path(file.filename or "").suffix.lower()
        if suffix not in {".wav", ".mp3"}:
            raise HTTPException(422, "WAV 또는 MP3 파일만 업로드할 수 있습니다.")
        try:
            data = await file.read(settings.max_audio_bytes + 1)
        finally:
            await file.close()
        if len(data) > settings.max_audio_bytes:
            raise HTTPException(413, "음성 파일은 10 MB 이하여야 합니다.")
        validate_audio(data, suffix)
        name = uuid4().hex + suffix
        await asyncio.to_thread((settings.upload_dir / name).write_bytes, data)
        return {"audio_path": name, "size_bytes": len(data)}

    @application.post("/v1/voice-mail/process")
    async def process(payload: ProcessRequest, request: Request):
        if graph is None and not settings.gemini_api_key.get_secret_value():
            raise HTTPException(503, "Gemini API 키를 등록한 뒤 앱을 다시 시작해 주세요.")
        audio_path = resolve_audio(settings, payload.audio_path)
        data = await asyncio.to_thread(audio_path.read_bytes)
        validate_audio(data, audio_path.suffix.lower())
        lock = request.app.state.locks.setdefault(payload.thread_id, asyncio.Lock())
        if lock.locked():
            raise HTTPException(409, "같은 실행 ID의 작업이 진행 중입니다.")
        config = {"configurable": {"thread_id": payload.thread_id}, "recursion_limit": 20}
        async with lock:
            try:
                state = await request.app.state.graph.ainvoke(
                    initial_state(str(audio_path)),
                    config=config,
                )
            except Exception as error:  # noqa: BLE001 - sanitize provider and checkpoint errors
                logger.warning("Voice mail processing failed (%s)", type(error).__name__)
                try:
                    await request.app.state.graph.aupdate_state(
                        config, {"sent": False, "delivery_status": "failed"}
                    )
                except Exception:  # noqa: BLE001 - a failed DB must not expose connection details
                    logger.warning("Could not persist the failed execution status.")
                raise HTTPException(
                    502,
                    "음성 분석 또는 메일 검수가 완료되지 않았습니다. 음성과 모델 설정을 확인해 주세요.",
                ) from None
            finally:
                request.app.state.locks.pop(payload.thread_id, None)
        return {"thread_id": payload.thread_id, "state": public_state(state)}

    @application.get("/v1/voice-mail/{thread_id}/history")
    async def history(
        request: Request,
        thread_id: str,
        limit: int = Query(default=30, ge=1, le=100),
    ):
        if (
            not thread_id
            or len(thread_id) > 80
            or not all(ch.isascii() and (ch.isalnum() or ch in "-_") for ch in thread_id)
        ):
            raise HTTPException(422, "실행 ID는 영문, 숫자, - 또는 _로 입력해 주세요.")
        config = {"configurable": {"thread_id": thread_id}}
        try:
            latest = await request.app.state.graph.aget_state(config)
            if not latest.values:
                raise HTTPException(404, "이 실행 ID의 이력이 없습니다.")
            snapshots = []
            async for snapshot in request.app.state.graph.aget_state_history(config, limit=limit):
                snapshots.append(
                    {
                        "checkpoint_id": snapshot.config["configurable"].get("checkpoint_id"),
                        "created_at": snapshot.created_at,
                        "next": list(snapshot.next),
                        "state": public_state(snapshot.values),
                    }
                )
        except HTTPException:
            raise
        except Exception as error:  # noqa: BLE001 - sanitize checkpoint connection errors
            logger.warning("History lookup failed (%s)", type(error).__name__)
            raise HTTPException(
                503, "이력을 불러오지 못했습니다. 잠시 후 다시 시도해 주세요."
            ) from None
        return {
            "thread_id": thread_id,
            "state": public_state(latest.values),
            "snapshots": snapshots,
            "limit": limit,
        }

    return application


app = create_app()
