"""Behavioral checks for bounded review, address-book reuse, and run isolation."""

from copy import deepcopy
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver

from app.contacts import MemoryContacts
from app.graph import build_graph, initial_state
from app.schemas import Critique, Draft, Extraction


def extraction(**changes) -> Extraction:
    data = {
        "transcript": "민수님에게 견적서 검토를 요청해 주세요.",
        "recipient_name": "민수",
        "recipient_email": "minsu@example.com",
        "deadline": "금요일 오후 3시",
        "subject": "견적서 검토 요청",
        "body": "민수님, 안녕하세요. 금요일 오후 3시까지 견적서 검토를 부탁드립니다.",
    }
    return Extraction(**(data | changes))


class ScriptedModel:
    """Deterministic model with observable inputs and controllable failures."""

    def __init__(self, extractions=None, scores=None):
        self.extractions = list(extractions or [extraction()])
        self.scores = list(scores or [4])
        self.audio_inputs = []
        self.review_inputs = []
        self.refinement_inputs = []
        self.fail_at = None

    async def extract(self, audio: bytes, audio_format: str) -> Extraction:
        self.audio_inputs.append((audio, audio_format))
        if self.fail_at == "extract":
            raise RuntimeError("Extraction failed")
        return self.extractions.pop(0)

    async def critique(self, state) -> Critique:
        self.review_inputs.append(deepcopy(state))
        if self.fail_at == "critique":
            raise RuntimeError("Review failed")
        score = self.scores.pop(0)
        feedback = [] if score >= 4 else ["요청 내용을 더 명확하게 표현해 주세요."]
        return Critique(score=score, feedback=feedback)

    async def refine(self, state) -> Draft:
        self.refinement_inputs.append(deepcopy(state))
        if self.fail_at == "refine":
            raise RuntimeError("Refinement failed")
        return Draft(
            subject=f"보완된 제목 {len(self.refinement_inputs)}",
            body=f"안녕하세요. {state.get('deadline') or '확인 후'} 회신을 부탁드립니다.",
        )


@pytest.fixture
def audio_path(tmp_path: Path) -> Path:
    path = tmp_path / "memo.wav"
    path.write_bytes(b"RIFF\x00\x00\x00\x00WAVEgraph-input-fixture")
    return path


def config(thread_id="test-thread") -> dict:
    return {"configurable": {"thread_id": thread_id}}


@pytest.mark.parametrize("audio_format", ["wav", "mp3"])
async def test_original_audio_bytes_reach_model_without_text_substitution(tmp_path, audio_format):
    audio = b"native-audio\x00\xff\x01"
    path = tmp_path / f"memo.{audio_format}"
    path.write_bytes(audio)
    model = ScriptedModel()
    graph = build_graph(model, MemoryContacts(), InMemorySaver())

    result = await graph.ainvoke(initial_state(str(path)), config())

    assert model.audio_inputs == [(audio, audio_format)]
    assert result["input_mode"] == "native_audio"
    assert result["transcript"] == extraction().transcript
    assert result["sent"] is True


async def test_prepared_draft_mode_is_preserved_without_claiming_native_audio(audio_path):
    model = ScriptedModel()
    graph = build_graph(model, MemoryContacts(), InMemorySaver())
    prepared_state = initial_state(str(audio_path))
    prepared_state["input_mode"] = "prepared_draft"

    result = await graph.ainvoke(prepared_state, config())

    assert result["input_mode"] == "prepared_draft"
    saved = await graph.aget_state(config())
    assert saved.values["input_mode"] == "prepared_draft"
    assert initial_state(str(audio_path))["input_mode"] == "native_audio"


@pytest.mark.parametrize("score", [4, 5])
async def test_passing_first_review_sends_without_refinement(audio_path, score):
    model = ScriptedModel(scores=[score])
    graph = build_graph(model, MemoryContacts(), InMemorySaver())

    result = await graph.ainvoke(initial_state(str(audio_path)), config())

    assert model.refinement_inputs == []
    assert result["iteration_count"] == 0
    assert len(result["review_history"]) == 1
    assert result["quality_score"] == score
    assert result["delivery_status"] == "simulated_sent"
    assert result["subject"] == extraction().subject
    assert result["review_history"][0] == {
        "iteration": 0,
        "score": score,
        "feedback": [],
        "subject": extraction().subject,
        "body": extraction().body,
        "decision": "pass",
    }


async def test_persistently_low_quality_stops_after_two_refinements(audio_path):
    model = ScriptedModel(scores=[2, 3, 3])
    graph = build_graph(model, MemoryContacts(), InMemorySaver())

    result = await graph.ainvoke(initial_state(str(audio_path)), config())

    assert len(model.refinement_inputs) == 2
    assert len(model.review_inputs) == 3
    assert result["iteration_count"] == 2
    assert [review["iteration"] for review in result["review_history"]] == [0, 1, 2]
    assert [review["score"] for review in result["review_history"]] == [2, 3, 3]
    assert [review["decision"] for review in result["review_history"]] == [
        "refine",
        "refine",
        "limit",
    ]
    assert result["sent"] is True
    assert result["quality_score"] == 3
    assert result["delivery_status"] == "simulated_sent_at_limit"


async def test_feedback_reaches_refinement_and_passing_review_stops_loop(audio_path):
    model = ScriptedModel(scores=[3, 4])
    graph = build_graph(model, MemoryContacts(), InMemorySaver())

    result = await graph.ainvoke(initial_state(str(audio_path)), config())

    assert len(model.refinement_inputs) == 1
    assert model.refinement_inputs[0]["feedback"] == ["요청 내용을 더 명확하게 표현해 주세요."]
    assert model.review_inputs[1]["subject"] == "보완된 제목 1"
    assert result["subject"] == "보완된 제목 1"
    assert result["deadline"] == "금요일 오후 3시"
    assert result["delivery_status"] == "simulated_sent"
    assert len(result["review_history"]) == 2
    first_review, corrected_review = result["review_history"]
    assert first_review["score"] == 3
    assert first_review["decision"] == "refine"
    assert first_review["subject"] == extraction().subject
    assert first_review["body"] == extraction().body
    assert first_review["feedback"] == model.refinement_inputs[0]["feedback"]
    assert corrected_review["score"] == 4
    assert corrected_review["decision"] == "pass"
    assert corrected_review["subject"] == result["subject"]
    assert corrected_review["body"] == result["body"]
    assert corrected_review["body"] == model.review_inputs[1]["body"]
    assert corrected_review["body"] != first_review["body"]
    assert corrected_review["feedback"] == []
    assert result["events"] == [
        "process_audio",
        "sync_contacts",
        "critique_draft",
        "refine_draft",
        "critique_draft",
        "send_email",
    ]


async def test_each_review_keeps_the_exact_draft_and_feedback_it_evaluated(audio_path):
    model = ScriptedModel(scores=[3, 2, 4])
    graph = build_graph(model, MemoryContacts(), InMemorySaver())

    result = await graph.ainvoke(initial_state(str(audio_path)), config())

    reviews = result["review_history"]
    assert [review["subject"] for review in reviews] == [
        extraction().subject,
        "보완된 제목 1",
        "보완된 제목 2",
    ]
    for review, evaluated_state in zip(reviews, model.review_inputs, strict=True):
        assert review["subject"] == evaluated_state["subject"]
        assert review["body"] == evaluated_state["body"]
        assert review["iteration"] == evaluated_state["iteration_count"]
    assert [review["feedback"] for review in reviews] == [
        ["요청 내용을 더 명확하게 표현해 주세요."],
        ["요청 내용을 더 명확하게 표현해 주세요."],
        [],
    ]
    assert [review["decision"] for review in reviews] == ["refine", "refine", "pass"]
    assert reviews[0]["body"] == extraction().body
    assert reviews[0]["body"] != result["body"]
    assert reviews[2]["body"] == result["body"]
    assert result["iteration_count"] == 2
    assert result["delivery_status"] == "simulated_sent"

    result["feedback"].append("Later state edit")
    result["subject"] = "Later subject edit"
    saved = await graph.aget_state(config())
    assert saved.values["review_history"] == reviews
    assert saved.values["review_history"][2]["feedback"] == []
    assert saved.values["review_history"][2]["subject"] == "보완된 제목 2"


async def test_existing_contact_is_resolved_when_audio_omits_email(audio_path):
    contacts = MemoryContacts({"Min Su": "existing@example.com"})
    model = ScriptedModel([extraction(recipient_name="  MIN   SU  ", recipient_email=None)])
    graph = build_graph(model, contacts, InMemorySaver())

    result = await graph.ainvoke(initial_state(str(audio_path)), config())

    assert result["recipient_email"] == "existing@example.com"
    assert list(result["contacts_db"].values()) == ["existing@example.com"]
    assert model.review_inputs[0]["recipient_email"] == "existing@example.com"


async def test_explicit_email_updates_address_book_for_a_different_thread(audio_path):
    contacts = MemoryContacts({"민수": "old@example.com"})
    model = ScriptedModel(
        [extraction(recipient_email="new@example.com"), extraction(recipient_email=None)],
        scores=[4, 4],
    )
    graph = build_graph(model, contacts, InMemorySaver())

    first = await graph.ainvoke(initial_state(str(audio_path)), config("first"))
    second = await graph.ainvoke(initial_state(str(audio_path)), config("second"))

    assert first["recipient_email"] == "new@example.com"
    assert second["recipient_email"] == "new@example.com"
    assert second["contacts_db"] == {"민수": "new@example.com"}


async def test_contacts_snapshots_are_shared_but_prior_snapshots_do_not_mutate(audio_path):
    model = ScriptedModel(
        [extraction(), extraction(recipient_name="지수", recipient_email="jisu@example.com")],
        scores=[4, 4],
    )
    graph = build_graph(model, MemoryContacts(), InMemorySaver())

    first = await graph.ainvoke(initial_state(str(audio_path)), config("first"))
    second = await graph.ainvoke(initial_state(str(audio_path)), config("second"))

    assert first["contacts_db"] == {"민수": "minsu@example.com"}
    assert second["contacts_db"] == {"민수": "minsu@example.com", "지수": "jisu@example.com"}


async def test_new_run_on_same_thread_resets_deadline_reviews_and_delivery_fields(audio_path):
    second_extraction = extraction(
        recipient_name="지수",
        recipient_email=None,
        deadline=None,
        subject="일정 문의",
        body="지수님, 안녕하세요. 가능한 일정을 알려 주세요.",
    )
    model = ScriptedModel([extraction(), second_extraction], scores=[2, 2, 2, 4])
    graph = build_graph(model, MemoryContacts(), InMemorySaver())
    first = await graph.ainvoke(initial_state(str(audio_path), "run-one"), config())

    second = await graph.ainvoke(initial_state(str(audio_path), "run-two"), config())

    assert first["iteration_count"] == 2
    assert second["run_id"] == "run-two"
    assert second["deadline"] is None
    assert second["subject"] == "일정 문의"
    assert second["body"] == second_extraction.body
    assert second["recipient_email"].endswith("@example.com")
    assert second["recipient_email"] != first["recipient_email"]
    assert second["iteration_count"] == 0
    assert second["feedback"] == []
    assert len(second["review_history"]) == 1
    assert second["review_history"][0]["iteration"] == 0
    assert model.review_inputs[-1]["sent"] is False
    assert second["delivery_status"] == "simulated_sent"


@pytest.mark.parametrize("phase", ["extract", "critique", "refine"])
async def test_failed_new_run_never_inherits_previous_sent_status(audio_path, phase):
    model = ScriptedModel([extraction(), extraction()], scores=[4, 2])
    graph = build_graph(model, MemoryContacts(), InMemorySaver())
    first = await graph.ainvoke(initial_state(str(audio_path), "completed-run"), config())
    assert first["sent"] is True
    model.fail_at = phase

    with pytest.raises(RuntimeError):
        await graph.ainvoke(initial_state(str(audio_path), "failed-run"), config())

    snapshot = await graph.aget_state(config())
    assert snapshot.values["run_id"] == "failed-run"
    assert snapshot.values["sent"] is False
    assert snapshot.values["delivery_status"] != "simulated_sent"
    assert "send_email" not in snapshot.values["events"]


async def test_unsupported_file_is_rejected_before_model_call(tmp_path):
    path = tmp_path / "memo.txt"
    path.write_text("Send a mail", encoding="utf-8")
    model = ScriptedModel()
    graph = build_graph(model, MemoryContacts(), InMemorySaver())

    with pytest.raises(ValueError, match="WAV and MP3"):
        await graph.ainvoke(initial_state(str(path)), config())

    assert model.audio_inputs == []
    snapshot = await graph.aget_state(config())
    assert snapshot.values["sent"] is False
