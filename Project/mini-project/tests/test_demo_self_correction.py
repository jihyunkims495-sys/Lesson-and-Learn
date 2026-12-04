"""Offline checks for the honestly scoped real-model demonstration adapter."""

import wave
from unittest.mock import AsyncMock

from langgraph.checkpoint.memory import InMemorySaver

from app.contacts import MemoryContacts
from app.graph import build_graph, initial_state
from app.schemas import Critique, Draft
from scripts.demo_self_correction import (
    SCOPE,
    SeededDraftModel,
    prepared_extraction,
    result_report,
    write_temporary_wave,
)


async def test_seeded_extract_bypasses_audio_and_delegates_real_review_methods():
    delegate = AsyncMock()
    delegate.critique.return_value = Critique(score=3, feedback=["기한을 포함하세요."])
    delegate.refine.return_value = Draft(
        subject="예산 제안서 검토 요청", body="검토를 부탁드립니다."
    )
    seeded = SeededDraftModel(delegate)
    extraction = await seeded.extract(b"not-sent-to-model", "wav")
    assert extraction == prepared_extraction()
    delegate.extract.assert_not_awaited()
    state = {"transcript": extraction.transcript, "deadline": extraction.deadline}
    assert (await seeded.critique(state)).score == 3
    assert (await seeded.refine(state)).subject == "예산 제안서 검토 요청"
    delegate.critique.assert_awaited_once_with(state)
    delegate.refine.assert_awaited_once_with(state)


async def test_same_graph_observes_scripted_loop_and_reports_actual_drafts(tmp_path):
    delegate = AsyncMock()
    delegate.critique.side_effect = [
        Critique(score=3, feedback=["기한과 완료 확인 요청을 포함하고 공손하게 표현하세요."]),
        Critique(score=4, feedback=[]),
    ]
    improved = Draft(
        subject="예산 제안서 검토 및 완료 확인 요청",
        body=(
            "지수님, 예산 제안서를 이번 주 금요일 오후 3시까지 검토해 주시고 "
            "완료하시면 확인 회신을 부탁드립니다. 감사합니다."
        ),
    )
    delegate.refine.return_value = improved
    audio_path = tmp_path / "carrier.wav"
    write_temporary_wave(audio_path)
    with wave.open(str(audio_path), "rb") as audio:
        assert audio.getnchannels() == 1
        assert audio.getnframes() > 0
    graph = build_graph(SeededDraftModel(delegate), MemoryContacts(), InMemorySaver())
    start = initial_state(str(audio_path))
    start["input_mode"] = "prepared_draft"
    state = await graph.ainvoke(start, config={"configurable": {"thread_id": "offline-loop"}})
    report = result_report("offline-loop", state)
    assert report["scope"] == SCOPE
    assert report["audio_extraction_verified"] is False
    assert state["input_mode"] == "prepared_draft"
    assert report["initial"]["body"] == "예산 제안서 확인해."
    assert report["loop_observed"] is True
    assert report["refinements"] == 1
    assert [review["score"] for review in report["reviews"]] == [3, 4]
    assert [review["decision"] for review in report["reviews"]] == ["refine", "pass"]
    assert report["reviews"][0]["body"] == report["initial"]["body"]
    assert report["reviews"][1]["body"] == improved.body
    assert report["final"]["body"] == improved.body
    assert report["final"]["recipient"] == "jisoo@example.com"
    assert state["events"] == [
        "process_audio",
        "sync_contacts",
        "critique_draft",
        "refine_draft",
        "critique_draft",
        "send_email",
    ]
    delegate.extract.assert_not_awaited()
