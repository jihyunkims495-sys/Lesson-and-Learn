"""Local HTTP workflow and failure-boundary tests with no external providers."""

import importlib
import io
import wave
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver

from app.config import Settings
from app.contacts import MemoryContacts
from app.graph import build_graph
from app.schemas import Critique, Extraction


def wav_bytes() -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\x00\x00" * 200)
    return output.getvalue()


class LocalModel:
    def __init__(self):
        self.fail = False
        self.audio_inputs = []

    async def extract(self, audio, audio_format):
        self.audio_inputs.append((audio, audio_format))
        if self.fail:
            raise RuntimeError("raw-provider-diagnostic-must-not-reach-http")
        return Extraction(
            transcript="민수님께 금요일까지 견적서를 검토해 달라고 메일 보내 주세요.",
            recipient_name="민수",
            recipient_email="minsu@example.com",
            deadline="금요일",
            subject="견적서 검토 요청",
            body="민수님, 안녕하세요. 금요일까지 견적서 검토를 부탁드립니다.",
        )

    async def critique(self, state):
        return Critique(score=4, feedback=[])

    async def refine(self, state):
        raise AssertionError("A passing draft should not require refinement")


@pytest.fixture
def local_app(tmp_path, monkeypatch):
    # Importing main creates its default ASGI app. Disable configuration-file
    # loading for that import as well as for our explicitly injected test app.
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    monkeypatch.setenv("OPENAI_API_KEY", "")
    monkeypatch.setenv("GEMINI_API_KEY", "")
    monkeypatch.setenv("DATABASE_URL", "")
    main = importlib.import_module("app.main")

    def forbidden_dependency(*args, **kwargs):
        raise AssertionError("Offline HTTP tests must not initialize external providers")

    monkeypatch.setattr(main, "GeminiAudioMailModel", forbidden_dependency)
    monkeypatch.setattr(main, "AsyncConnectionPool", forbidden_dependency)
    settings = Settings(
        _env_file=None,
        upload_dir=tmp_path / "uploads",
        openai_api_key="",
        gemini_api_key="",
        database_url="",
        max_audio_bytes=1024,
    )
    model = LocalModel()
    graph = build_graph(model, MemoryContacts(), InMemorySaver())
    app = main.create_app(settings, graph=graph)
    with TestClient(app) as client:
        yield client, model, settings.upload_dir


def upload_wav(client) -> str:
    response = client.post(
        "/v1/voice-mail/upload", files={"file": ("memo.wav", wav_bytes(), "audio/wav")}
    )
    assert response.status_code == 201
    return response.json()["audio_path"]


def test_upload_process_and_checkpoint_history_round_trip(local_app):
    client, model, upload_dir = local_app
    data = wav_bytes()
    upload = client.post("/v1/voice-mail/upload", files={"file": ("memo.wav", data, "audio/wav")})
    assert upload.status_code == 201
    assert upload.json()["size_bytes"] == len(data)
    audio_path = upload.json()["audio_path"]
    assert (upload_dir / audio_path).read_bytes() == data

    process = client.post(
        "/v1/voice-mail/process", json={"audio_path": audio_path, "thread_id": "mail-roundtrip"}
    )
    assert process.status_code == 200
    state = process.json()["state"]
    assert state["sent"] is True
    assert state["delivery_status"] == "simulated_sent"
    assert state["contacts_db"] == {"민수": "minsu@example.com"}
    assert "audio_path" not in state
    assert model.audio_inputs == [(data, "wav")]

    history = client.get("/v1/voice-mail/mail-roundtrip/history?limit=3")
    assert history.status_code == 200
    result = history.json()
    assert result["thread_id"] == "mail-roundtrip"
    assert result["state"] == state
    assert 1 <= len(result["snapshots"]) <= 3
    assert result["snapshots"][0]["state"] == state
    assert all("audio_path" not in snapshot["state"] for snapshot in result["snapshots"])


def test_history_for_unknown_thread_returns_404(local_app):
    client, _, _ = local_app
    response = client.get("/v1/voice-mail/no-such-thread/history")
    assert response.status_code == 404


@pytest.mark.parametrize("thread_id", ["", "한글", "contains space", "a" * 81])
def test_invalid_process_thread_id_is_rejected(local_app, thread_id):
    client, model, _ = local_app
    response = client.post(
        "/v1/voice-mail/process", json={"audio_path": "memo.wav", "thread_id": thread_id}
    )
    assert response.status_code == 422
    assert model.audio_inputs == []


@pytest.mark.parametrize("thread_id", ["한글", "contains space", "a" * 81])
def test_invalid_history_thread_id_is_rejected(local_app, thread_id):
    client, _, _ = local_app
    response = client.get(f"/v1/voice-mail/{thread_id}/history")
    assert response.status_code == 422


@pytest.mark.parametrize("absolute", [False, True])
def test_audio_paths_outside_upload_directory_are_rejected(local_app, absolute):
    client, model, upload_dir = local_app
    outside = upload_dir.parent / "outside.wav"
    outside.write_bytes(wav_bytes())
    path = str(outside) if absolute else "../outside.wav"

    response = client.post(
        "/v1/voice-mail/process", json={"audio_path": path, "thread_id": "outside"}
    )

    assert response.status_code == 422
    assert model.audio_inputs == []


@pytest.mark.parametrize(
    ("filename", "data"),
    [
        ("memo.txt", b"not audio"),
        ("memo.wav", b"not audio"),
        ("memo.wav", b""),
        ("memo.mp3", wav_bytes()),
        ("memo.wav", b"RIFF\x00\x00\x00\x00WAVE"),
    ],
)
def test_invalid_or_mismatched_audio_upload_is_rejected(local_app, filename, data):
    client, model, upload_dir = local_app
    response = client.post(
        "/v1/voice-mail/upload", files={"file": (filename, data, "application/octet-stream")}
    )
    assert response.status_code == 422
    assert list(upload_dir.iterdir()) == []
    assert model.audio_inputs == []


def test_oversized_upload_is_rejected_without_saving_file(local_app):
    client, _, upload_dir = local_app
    response = client.post(
        "/v1/voice-mail/upload", files={"file": ("memo.wav", b"x" * 1025, "audio/wav")}
    )
    assert response.status_code == 413
    assert list(upload_dir.iterdir()) == []


def test_oversized_existing_audio_is_rejected_before_model_call(local_app):
    client, model, upload_dir = local_app
    (upload_dir / "large.wav").write_bytes(b"x" * 1025)
    response = client.post(
        "/v1/voice-mail/process", json={"audio_path": "large.wav", "thread_id": "large"}
    )
    assert response.status_code == 413
    assert model.audio_inputs == []


def test_invalid_existing_audio_is_rejected_before_model_call(local_app):
    client, model, upload_dir = local_app
    (upload_dir / "invalid.wav").write_bytes(b"not audio")
    response = client.post(
        "/v1/voice-mail/process", json={"audio_path": "invalid.wav", "thread_id": "invalid"}
    )
    assert response.status_code == 422
    assert model.audio_inputs == []


def test_failed_reused_thread_has_sanitized_error_and_persisted_unsent_status(local_app):
    client, model, _ = local_app
    audio_path = upload_wav(client)
    payload = {"audio_path": audio_path, "thread_id": "reused-thread"}
    first = client.post("/v1/voice-mail/process", json=payload)
    assert first.status_code == 200
    assert first.json()["state"]["sent"] is True
    first_run_id = first.json()["state"]["run_id"]
    model.fail = True

    failed = client.post("/v1/voice-mail/process", json=payload)

    assert failed.status_code == 502
    assert "raw-provider-diagnostic" not in failed.text
    assert "RuntimeError" not in failed.text
    history = client.get("/v1/voice-mail/reused-thread/history")
    assert history.status_code == 200
    current = history.json()["state"]
    assert current["run_id"] != first_run_id
    assert current["sent"] is False
    assert current["delivery_status"] == "failed"
    assert current["review_history"] == []
    assert current["subject"] == ""


def test_jinja_workspace_static_assets_and_health_are_served(local_app):
    client, model, _ = local_app
    home = client.get("/")
    assert home.status_code == 200
    assert "text/html" in home.headers["content-type"]
    assert "Voice Desk" in home.text
    assert "메일 만들기" in home.text
    assert "{{" not in home.text
    assert client.get("/static/style.css").status_code == 200
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/health").json() == {
        "status": "ok",
        "delivery_mode": "console_simulation",
        "audio_provider": "google_genai",
        "audio_model": "gemini-3.6-flash",
        "audio_ready": False,
    }
    assert model.audio_inputs == []


def test_production_route_rejects_missing_gemini_key_before_invoking_graph(
    local_app, tmp_path, monkeypatch
):
    _, model, _ = local_app
    main = importlib.import_module("app.main")
    graph_calls = []

    async def no_op(*args, **kwargs):
        return None

    async def unexpected_graph_call(*args, **kwargs):
        graph_calls.append(True)
        raise AssertionError("A missing Gemini key must be rejected before graph execution")

    resource = SimpleNamespace(wait=no_op, setup=no_op)

    @asynccontextmanager
    async def local_resource(*args, **kwargs):
        yield resource

    # Exercise the production factory branch while replacing each connection
    # boundary. The request must stop before either extraction or review.
    monkeypatch.setattr(main, "AsyncConnectionPool", local_resource)
    monkeypatch.setattr(main, "PostgresContacts", lambda pool: resource)
    monkeypatch.setattr(
        main, "AsyncPostgresSaver", SimpleNamespace(from_conn_string=local_resource)
    )
    monkeypatch.setattr(main, "GeminiAudioMailModel", lambda **kwargs: model)
    monkeypatch.setattr(
        main,
        "build_graph",
        lambda *args: SimpleNamespace(ainvoke=unexpected_graph_call),
    )
    settings = Settings(
        _env_file=None,
        upload_dir=tmp_path / "production-uploads",
        openai_api_key="test-placeholder-never-sent",
        gemini_api_key="",
        database_url="test-placeholder-never-connected",
    )
    with TestClient(main.create_app(settings)) as client:
        audio_path = upload_wav(client)
        response = client.post(
            "/v1/voice-mail/process",
            json={"audio_path": audio_path, "thread_id": "missing-gemini"},
        )

    assert response.status_code == 503
    assert graph_calls == []
    assert model.audio_inputs == []
