"""Opt-in checks against the mini project's dedicated local PostgreSQL service."""

import asyncio
import io
import os
import wave
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import ProgrammingError, connect
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

import app.main as main_module
from app.config import Settings
from app.contacts import PostgresContacts
from app.graph import build_graph, initial_state
from app.schemas import Critique, Draft, Extraction

pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        os.getenv("RUN_POSTGRES_TESTS") != "1",
        reason="Set RUN_POSTGRES_TESTS=1 to use the dedicated local PostgreSQL service.",
    ),
]


@pytest.fixture
def local_database_url() -> str:
    """Use an isolated schema; refuse unrelated targets without revealing DSNs."""
    database_url = Settings().database_url.get_secret_value()
    try:
        options = conninfo_to_dict(database_url)
    except ProgrammingError:
        pytest.fail("A valid dedicated local PostgreSQL connection is required.", pytrace=False)
    if options.get("host") not in {"127.0.0.1", "localhost"} or options.get("port") != "5545":
        pytest.fail("PostgreSQL tests only target the dedicated loopback port 5545.", pytrace=False)
    with connect(database_url, autocommit=True) as connection:
        connection.execute("CREATE SCHEMA IF NOT EXISTS voice_mail_tests")
    return make_conninfo(database_url, options="-c search_path=voice_mail_tests")


class PersistenceModel:
    """No external models: results exercise the graph and the local database."""

    def __init__(self, marker: str, scores: list[int] | None = None) -> None:
        self.marker = marker
        self.scores = list(scores or [4])

    async def extract(self, audio: bytes, audio_format: str) -> Extraction:
        assert audio and audio_format == "wav"
        return Extraction(
            transcript="Please review the proposal by Friday.",
            recipient_name=f"DB Test {self.marker}",
            recipient_email=f"first-{self.marker}@example.com",
            deadline="Friday",
            subject="Proposal review",
            body="Hello, please review the proposal by Friday. Thank you.",
        )

    async def critique(self, state) -> Critique:
        score = self.scores.pop(0)
        return Critique(score=score, feedback=[] if score >= 4 else ["Clarify the request."])

    async def refine(self, state) -> Draft:
        return Draft(subject="Proposal review request", body=state["body"])


def make_wav() -> bytes:
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(bytes(3200))
    return buffer.getvalue()


def new_pool(database_url: str) -> AsyncConnectionPool:
    return AsyncConnectionPool(
        database_url,
        min_size=1,
        max_size=2,
        kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": 0},
        open=False,
    )


def test_checkpoint_and_contacts_survive_new_connection_contexts(local_database_url, tmp_path):
    asyncio.run(
        checkpoint_and_contacts_roundtrip(local_database_url, tmp_path),
        loop_factory=asyncio.SelectorEventLoop,
    )


async def checkpoint_and_contacts_roundtrip(local_database_url, tmp_path):
    marker = uuid4().hex
    thread_id = f"postgres-roundtrip-{marker}"
    run_id = f"run-{marker}"
    config = {"configurable": {"thread_id": thread_id}}
    audio_path = tmp_path / "memo.wav"
    audio_path.write_bytes(make_wav())

    async with (
        new_pool(local_database_url) as first_pool,
        AsyncPostgresSaver.from_conn_string(local_database_url) as first_saver,
    ):
        await first_pool.wait(timeout=10)
        first_contacts = PostgresContacts(first_pool)
        await first_contacts.setup()
        await first_saver.setup()
        first_graph = build_graph(PersistenceModel(marker, [2, 4]), first_contacts, first_saver)
        final_state = await first_graph.ainvoke(initial_state(str(audio_path), run_id), config)
        first_snapshot = await first_graph.aget_state(config)
        checkpoint_id = first_snapshot.config["configurable"]["checkpoint_id"]
        assert final_state["delivery_status"] == "simulated_sent"
        assert final_state["iteration_count"] == 1

    async with (
        new_pool(local_database_url) as second_pool,
        AsyncPostgresSaver.from_conn_string(local_database_url) as second_saver,
    ):
        await second_pool.wait(timeout=10)
        second_contacts = PostgresContacts(second_pool)
        await second_contacts.setup()
        await second_saver.setup()
        second_graph = build_graph(PersistenceModel(marker), second_contacts, second_saver)
        restored = await second_graph.aget_state(config)
        history = [item async for item in second_graph.aget_state_history(config)]

        assert restored.values == final_state
        assert restored.config["configurable"]["checkpoint_id"] == checkpoint_id
        assert restored.next == ()
        assert len(history) >= 7
        assert history[0].values["run_id"] == run_id
        assert any(item.values.get("quality_score") == 2 for item in history)

        resolved, snapshot = await second_contacts.sync(f"  DB   TEST  {marker} ", None)
        assert resolved == f"first-{marker}@example.com"
        assert snapshot[f"DB TEST {marker}"] == resolved
        updated, _ = await second_contacts.sync(
            f"DB Test {marker}", f"updated-{marker}@example.com"
        )
        assert updated == f"updated-{marker}@example.com"

    async with new_pool(local_database_url) as third_pool:
        await third_pool.wait(timeout=10)
        third_contacts = PostgresContacts(third_pool)
        resolved, snapshot = await third_contacts.sync(f"DB Test {marker}", None)
        assert resolved == f"updated-{marker}@example.com"
        assert snapshot[f"DB Test {marker}"] == resolved


def test_real_lifespan_initializes_saver_and_history_survives_restart(
    local_database_url, tmp_path, monkeypatch
):
    marker = uuid4().hex
    thread_id = f"lifespan-restart-{marker}"
    model = PersistenceModel(marker)
    monkeypatch.setattr(main_module, "GeminiAudioMailModel", lambda **kwargs: model)
    settings = Settings(
        _env_file=None,
        database_url=local_database_url,
        openai_api_key="not-used-by-deterministic-test",
        gemini_api_key="not-used-by-deterministic-test",
        upload_dir=tmp_path / "uploads",
    )

    backend_options = {"loop_factory": asyncio.SelectorEventLoop}
    with TestClient(main_module.create_app(settings), backend_options=backend_options) as client:
        assert isinstance(client.app.state.graph.checkpointer, AsyncPostgresSaver)
        uploaded = client.post(
            "/v1/voice-mail/upload", files={"file": ("memo.wav", make_wav(), "audio/wav")}
        )
        assert uploaded.status_code == 201
        processed = client.post(
            "/v1/voice-mail/process",
            json={"audio_path": uploaded.json()["audio_path"], "thread_id": thread_id},
        )
        assert processed.status_code == 200
        expected_state = processed.json()["state"]
        assert expected_state["sent"] is True
        history = client.get(f"/v1/voice-mail/{thread_id}/history")
        assert history.status_code == 200
        first_checkpoint = history.json()["snapshots"][0]["checkpoint_id"]

    with TestClient(
        main_module.create_app(settings), backend_options=backend_options
    ) as restarted_client:
        assert isinstance(restarted_client.app.state.graph.checkpointer, AsyncPostgresSaver)
        history = restarted_client.get(f"/v1/voice-mail/{thread_id}/history")
        assert history.status_code == 200
        restored = history.json()
        assert restored["state"] == expected_state
        assert restored["snapshots"][0]["checkpoint_id"] == first_checkpoint
        assert "audio_path" not in restored["state"]
        assert len(restored["snapshots"]) >= 5
