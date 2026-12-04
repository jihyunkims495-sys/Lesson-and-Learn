"""Prepared-text scenario with real model review/refinement and PostgreSQL history.

Run explicitly with ``python -m scripts.demo_self_correction --live``.
This demonstrates the self-correction loop; it does not verify audio extraction.
"""

import argparse
import asyncio
import json
import re
import wave
from collections.abc import Callable
from contextlib import AsyncExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from app.config import ROOT, Settings
from app.contacts import PostgresContacts
from app.graph import MAX_REFINEMENTS, PASS_SCORE, MailModel, build_graph, initial_state
from app.llm import GeminiAudioMailModel
from app.runtime import loop_factory
from app.schemas import Critique, Draft, Extraction, VoiceMailState

SCOPE = "prepared_draft_real_critic_refiner"


def prepared_extraction() -> Extraction:
    """Fictional source facts and a deliberately incomplete starting draft."""
    return Extraction(
        transcript=(
            "지수님께 예산 제안서를 이번 주 금요일 오후 3시까지 검토해 주시고, "
            "검토가 끝나면 완료 확인 회신도 부탁드린다고 메일 보내 주세요. "
            "지수님 이메일 주소는 jisoo@example.com입니다."
        ),
        recipient_name="지수",
        recipient_email="jisoo@example.com",
        deadline="이번 주 금요일 오후 3시",
        subject="확인",
        body="예산 제안서 확인해.",
    )


class SeededDraftModel:
    """Bypass extraction intentionally; delegate every review/refinement unchanged."""

    def __init__(self, delegate: MailModel) -> None:
        self.delegate = delegate

    async def extract(self, audio: bytes, audio_format: str) -> Extraction:
        # The graph reads a temporary valid WAV, but no audio is sent to a model here.
        return prepared_extraction()

    async def critique(self, state: VoiceMailState) -> Critique:
        return await self.delegate.critique(state)

    async def refine(self, state: VoiceMailState) -> Draft:
        return await self.delegate.refine(state)


def write_temporary_wave(path: Path) -> None:
    """Create a valid short silent WAV for the graph's existing file input contract."""
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(16000)
        audio.writeframes(b"\x00\x00" * 160)


def result_report(thread_id: str, state: VoiceMailState) -> dict:
    initial = prepared_extraction()
    reviews = state.get("review_history", [])
    evaluations = []
    for review in reviews:
        score = review["score"]
        iteration = review["iteration"]
        decision = (
            "pass" if score >= PASS_SCORE else "limit" if iteration >= MAX_REFINEMENTS else "refine"
        )
        evaluations.append(
            {
                "iteration": iteration,
                "subject": review.get("subject"),
                "body": review.get("body"),
                "score": score,
                "feedback": review["feedback"],
                "decision": review.get("decision", decision),
            }
        )
    loop_observed = (
        state.get("iteration_count", 0) >= 1
        and len(reviews) >= 2
        and "refine_draft" in state.get("events", [])
    )
    return {
        "scope": SCOPE,
        "audio_extraction_verified": False,
        "scenario": "가상의 원문과 미흡한 초안을 미리 준비하고 실제 모델이 검수·보완합니다.",
        "audio_note": "임시 무음 WAV는 그래프 입력 형식용이며 모델에 전달하지 않습니다.",
        "thread_id": thread_id,
        "pass_score": PASS_SCORE,
        "max_refinements": MAX_REFINEMENTS,
        "initial": initial.model_dump(mode="json"),
        "reviews": evaluations,
        "loop_observed": loop_observed,
        "refinements": state.get("iteration_count", 0),
        "final": {
            "recipient": state.get("recipient_email"),
            "subject": state.get("subject"),
            "body": state.get("body"),
            "score": state.get("quality_score"),
            "delivery_status": state.get("delivery_status"),
        },
        "node_events": state.get("events", []),
    }


async def run_live(thread_id: str, delegate: MailModel) -> dict:
    settings = Settings()
    if not settings.database_url.get_secret_value():
        raise RuntimeError("PostgreSQL is not configured.")
    artifact_dir = ROOT / "artifacts"
    artifact_dir.mkdir(parents=True, exist_ok=True)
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
        graph = build_graph(SeededDraftModel(delegate), contacts, checkpointer)
        with TemporaryDirectory(prefix="self-correction-", dir=artifact_dir) as temporary:
            audio_path = Path(temporary) / "prepared-input.wav"
            write_temporary_wave(audio_path)
            start = initial_state(str(audio_path))
            start["input_mode"] = "prepared_draft"
            state = await graph.ainvoke(
                start,
                config={"configurable": {"thread_id": thread_id}, "recursion_limit": 20},
            )
        return result_report(thread_id, state)


def configured_model(settings: Settings) -> MailModel:
    return GeminiAudioMailModel(
        gemini_api_key=settings.gemini_api_key.get_secret_value(),
        openai_api_key=settings.openai_api_key.get_secret_value(),
        audio_model=settings.gemini_audio_model,
        text_model=settings.openai_text_model,
    )


def main(model_factory: Callable[[Settings], MailModel] = configured_model) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Allow actual critic/refiner requests")
    parser.add_argument("--thread-id", default="self-correction-" + uuid4().hex[:12])
    args = parser.parse_args()
    if not args.live:
        parser.error("Pass --live to run actual critic/refiner model requests.")
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,80}", args.thread_id):
        parser.error("thread-id must contain 1–80 letters, digits, underscores or hyphens.")
    print(json.dumps({"scope": SCOPE, "thread_id": args.thread_id}, ensure_ascii=False), flush=True)
    try:
        report = asyncio.run(
            run_live(args.thread_id, model_factory(Settings())), loop_factory=loop_factory
        )
    except Exception as exc:  # noqa: BLE001 - redact the CLI boundary, including provider errors
        # Do not print credentials, connection strings, SDK request headers, or raw tracebacks.
        print(json.dumps({"scope": SCOPE, "error_type": type(exc).__name__}), flush=True)
        raise SystemExit(1) from None
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    if not report["loop_observed"]:
        print("검수·보완 순환이 관찰되지 않았습니다. 점수나 보완 횟수를 강제하지 않았습니다.")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
