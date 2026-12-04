"""Offline adapter contract checks; no network calls or credential access."""

import base64
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import ValidationError

from app import llm
from app.schemas import Critique, Draft


@pytest.fixture
def extracted_payload():
    return {
        "transcript": "김민수님께 다음 주 금요일까지 제안서 검토를 부탁해 주세요.",
        "recipient_name": "김민수",
        "recipient_email": None,
        "deadline": "다음 주 금요일",
        "subject": "제안서 검토 요청",
        "body": "안녕하세요. 다음 주 금요일까지 제안서 검토를 부탁드립니다.",
    }


@pytest.fixture
def adapter(monkeypatch, extracted_payload):
    audio = SimpleNamespace(
        ainvoke=AsyncMock(
            return_value=SimpleNamespace(content=json.dumps(extracted_payload, ensure_ascii=False))
        )
    )
    critic = SimpleNamespace(
        ainvoke=AsyncMock(
            return_value=Critique(score=3, feedback=["요청을 더 간결하게 표현하세요."])
        )
    )
    refiner = SimpleNamespace(
        ainvoke=AsyncMock(
            return_value=Draft(
                subject="제안서 검토 요청",
                body="다음 주 금요일까지 제안서 검토를 부탁드립니다.",
            )
        )
    )
    text = Mock()
    text.with_structured_output.side_effect = [critic, refiner]
    initializer = Mock(side_effect=[audio, text])
    monkeypatch.setattr(llm, "init_chat_model", initializer)
    model = llm.GeminiAudioMailModel(
        gemini_api_key="offline-gemini-placeholder", openai_api_key="offline-openai-placeholder"
    )
    return SimpleNamespace(
        model=model, audio=audio, critic=critic, refiner=refiner, text=text, init=initializer
    )


def test_explicit_credentials_and_audio_endpoint_configuration(adapter):
    assert adapter.init.call_count == 2
    for call in adapter.init.call_args_list:
        assert call.kwargs["timeout"] == 60
        assert call.kwargs["max_retries"] == 1
    audio_call, text_call = adapter.init.call_args_list
    assert audio_call.args == ("gemini-3.6-flash",)
    assert audio_call.kwargs["api_key"] == "offline-gemini-placeholder"
    assert audio_call.kwargs["model_provider"] == "google_genai"
    assert audio_call.kwargs["vertexai"] is False
    assert text_call.args == ("gpt-4.1-mini",)
    assert text_call.kwargs["api_key"] == "offline-openai-placeholder"
    assert text_call.kwargs["model_provider"] == "openai"
    assert text_call.kwargs["base_url"] == "https://api.openai.com/v1"
    assert text_call.kwargs["use_responses_api"] is False
    adapter.text.with_structured_output.assert_any_call(Critique, method="json_schema", strict=True)
    adapter.text.with_structured_output.assert_any_call(Draft, method="json_schema", strict=True)


@pytest.mark.parametrize("audio_format", ["wav", "mp3"])
async def test_extract_sends_original_audio_directly_to_model(adapter, audio_format):
    original = b"offline-audio-bytes\x00\xff"
    result = await adapter.model.extract(original, audio_format)
    messages = adapter.audio.ainvoke.call_args.args[0]
    assert isinstance(messages[0], SystemMessage)
    assert isinstance(messages[1], HumanMessage)
    block = next(block for block in messages[1].content if block["type"] == "audio")
    assert block["mime_type"] == ("audio/wav" if audio_format == "wav" else "audio/mpeg")
    assert base64.b64decode(block["base64"], validate=True) == original
    assert result.recipient_name == "김민수"
    assert result.recipient_email is None
    assert result.deadline == "다음 주 금요일"
    adapter.critic.ainvoke.assert_not_awaited()
    adapter.text.ainvoke.assert_not_called()


@pytest.mark.parametrize("fenced", [False, True])
async def test_normal_and_fenced_json_extraction(adapter, extracted_payload, fenced):
    encoded = json.dumps(extracted_payload, ensure_ascii=False)
    adapter.audio.ainvoke.return_value.content = f"```json\n{encoded}\n```" if fenced else encoded
    result = await adapter.model.extract(b"audio", "wav")
    assert result.model_dump() == extracted_payload


async def test_text_content_blocks_are_parsed(adapter, extracted_payload):
    adapter.audio.ainvoke.return_value.content = [
        {"type": "text", "text": json.dumps(extracted_payload)}
    ]
    result = await adapter.model.extract(b"audio", "wav")
    assert result.transcript == extracted_payload["transcript"]


async def test_audio_model_metadata_is_diagnostic_without_changing_extraction(
    adapter, extracted_payload
):
    adapter.audio.ainvoke.return_value.response_metadata = {
        "model_name": "provider-reported-name",
        "model_version": "provider-reported-version",
    }
    result = await adapter.model.extract(b"audio", "wav")
    assert result.model_dump() == extracted_payload
    assert adapter.model.last_audio_model_name == "provider-reported-name"
    assert adapter.model.last_audio_model_version == "provider-reported-version"


@pytest.mark.parametrize("invalid", ["not JSON", "{}", "[]", "{} trailing"])
async def test_malformed_or_incomplete_model_output_is_rejected(adapter, invalid):
    adapter.audio.ainvoke.return_value.content = invalid
    with pytest.raises((ValueError, ValidationError)):
        await adapter.model.extract(b"audio", "wav")


async def test_missing_recipient_is_rejected(adapter, extracted_payload):
    del extracted_payload["recipient_name"]
    adapter.audio.ainvoke.return_value.content = json.dumps(extracted_payload)
    with pytest.raises(ValidationError):
        await adapter.model.extract(b"audio", "wav")


@pytest.mark.parametrize("audio,audio_format", [(b"", "wav"), (b"audio", "webm")])
async def test_invalid_audio_is_rejected_before_model_call(adapter, audio, audio_format):
    with pytest.raises(ValueError):
        await adapter.model.extract(audio, audio_format)
    adapter.audio.ainvoke.assert_not_awaited()


async def test_missing_gemini_key_allows_construction_but_audio_never_falls_back(monkeypatch):
    monkeypatch.setenv("GOOGLE_API_KEY", "unrelated-shell-placeholder")
    text = Mock()
    structured = SimpleNamespace(ainvoke=AsyncMock())
    text.with_structured_output.return_value = structured
    initializer = Mock(return_value=text)
    monkeypatch.setattr(llm, "init_chat_model", initializer)
    model = llm.GeminiAudioMailModel(gemini_api_key="", openai_api_key="offline-openai-placeholder")
    assert model.audio_model is None
    initializer.assert_called_once()
    assert initializer.call_args.args == ("gpt-4.1-mini",)
    assert initializer.call_args.kwargs["model_provider"] == "openai"
    with pytest.raises(ValueError, match="GEMINI_API_KEY"):
        await model.extract(b"audio", "wav")
    text.ainvoke.assert_not_called()
    structured.ainvoke.assert_not_awaited()


async def test_gemini_failure_does_not_send_audio_to_openai(adapter):
    adapter.audio.ainvoke.side_effect = RuntimeError("mock Gemini failure")
    with pytest.raises(RuntimeError, match="mock Gemini failure"):
        await adapter.model.extract(b"audio", "wav")
    adapter.text.ainvoke.assert_not_called()
    adapter.critic.ainvoke.assert_not_awaited()
    adapter.refiner.ainvoke.assert_not_awaited()
    assert adapter.init.call_count == 2


async def test_critic_and_refiner_receive_original_transcript_and_deadline(
    adapter, extracted_payload
):
    state = {
        **extracted_payload,
        "feedback": ["요청을 간결하게 표현하세요."],
        "contacts_db": {"unrelated": "unrelated@example.com"},
    }
    critique = await adapter.model.critique(state)
    draft = await adapter.model.refine(state)
    assert critique.score == 3
    assert "다음 주 금요일" in draft.body
    for mocked in (adapter.critic.ainvoke, adapter.refiner.ainvoke):
        messages = mocked.call_args.args[0]
        assert isinstance(messages[0], SystemMessage)
        assert isinstance(messages[1], HumanMessage)
        context = json.loads(messages[1].content)
        assert context["transcript"] == extracted_payload["transcript"]
        assert context["deadline"] == extracted_payload["deadline"]
        assert "contacts_db" not in context


async def test_previous_feedback_does_not_bias_critic_but_reaches_refiner(
    adapter, extracted_payload
):
    previous_feedback = [
        "PREVIOUS_REVIEW_SENTINEL: 검토해 주시면 감사하겠습니다 표현을 추가하세요."
    ]
    state = {
        **extracted_payload,
        "body": "다음 주 금요일까지 검토해 주시면 감사하겠습니다.",
        "feedback": previous_feedback,
    }
    await adapter.model.critique(state)
    await adapter.model.refine(state)
    critic_content = adapter.critic.ainvoke.call_args.args[0][1].content
    refiner_content = adapter.refiner.ainvoke.call_args.args[0][1].content
    critic_context = json.loads(critic_content)
    refiner_context = json.loads(refiner_content)
    assert "PREVIOUS_REVIEW_SENTINEL" not in critic_content
    assert "feedback" not in critic_context
    assert refiner_context["feedback"] == previous_feedback
    for context in (critic_context, refiner_context):
        assert context["transcript"] == state["transcript"]
        assert context["recipient_name"] == state["recipient_name"]
        assert context["deadline"] == state["deadline"]
        assert context["subject"] == state["subject"]
        assert context["body"] == state["body"]
