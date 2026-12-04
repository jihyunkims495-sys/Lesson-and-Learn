"""Five-node, bounded self-correction workflow."""

import asyncio
import logging
from pathlib import Path
from typing import Literal, Protocol
from uuid import uuid4

from langgraph.graph import END, START, StateGraph

from app.contacts import Contacts
from app.schemas import Critique, Draft, Extraction, VoiceMailState

logger = logging.getLogger(__name__)
MAX_REFINEMENTS = 2
PASS_SCORE = 4


def initial_state(audio_path: str, run_id: str | None = None) -> VoiceMailState:
    """Reset every per-run channel before a reused thread begins a new attempt.

    LangGraph checkpoints its input before the first node. Supplying these reset
    values prevents a failed new attempt from appearing to have sent an earlier
    run's email.
    """
    return {
        "audio_path": audio_path,
        "input_mode": "native_audio",
        "run_id": run_id or str(uuid4()),
        "transcript": "",
        "recipient_name": "",
        "recipient_email": None,
        "deadline": None,
        "subject": "",
        "body": "",
        "contacts_db": {},
        "quality_score": 0,
        "feedback": [],
        "iteration_count": 0,
        "review_history": [],
        "events": [],
        "sent": False,
        "delivery_status": "processing",
    }


class MailModel(Protocol):
    async def extract(self, audio: bytes, audio_format: str) -> Extraction: ...

    async def critique(self, state: VoiceMailState) -> Critique: ...

    async def refine(self, state: VoiceMailState) -> Draft: ...


def build_graph(model: MailModel, contacts: Contacts, checkpointer=None):
    """Compile the workflow with dependency injection for meaningful offline tests."""

    async def process_audio(state: VoiceMailState) -> dict:
        audio_path = Path(state["audio_path"])
        audio_format = audio_path.suffix.lower().removeprefix(".")
        if audio_format not in {"wav", "mp3"}:
            raise ValueError("Only WAV and MP3 audio are supported.")
        audio = await asyncio.to_thread(audio_path.read_bytes)
        extracted = await model.extract(audio, audio_format)
        data = extracted.model_dump(mode="json")
        return {
            **data,
            "input_mode": state.get("input_mode", "native_audio"),
            "run_id": state.get("run_id") or str(uuid4()),
            "contacts_db": {},
            "quality_score": 0,
            "feedback": [],
            "iteration_count": 0,
            "review_history": [],
            "events": ["process_audio"],
            "sent": False,
            "delivery_status": "draft",
        }

    async def sync_contacts(state: VoiceMailState) -> dict:
        recipient_email, snapshot = await contacts.sync(
            state["recipient_name"], state.get("recipient_email")
        )
        return {
            "recipient_email": recipient_email,
            "contacts_db": snapshot,
            "events": [*state["events"], "sync_contacts"],
        }

    async def critique_draft(state: VoiceMailState) -> dict:
        critique = await model.critique(state)
        decision = (
            "pass"
            if critique.score >= PASS_SCORE
            else "limit"
            if state["iteration_count"] >= MAX_REFINEMENTS
            else "refine"
        )
        review = {
            "iteration": state["iteration_count"],
            "score": critique.score,
            "feedback": list(critique.feedback),
            "subject": state["subject"],
            "body": state["body"],
            "decision": decision,
        }
        return {
            "quality_score": critique.score,
            "feedback": list(critique.feedback),
            "review_history": [*state["review_history"], review],
            "events": [*state["events"], "critique_draft"],
        }

    def route_review(state: VoiceMailState) -> Literal["refine_draft", "send_email"]:
        if state["quality_score"] >= PASS_SCORE or state["iteration_count"] >= MAX_REFINEMENTS:
            return "send_email"
        return "refine_draft"

    async def refine_draft(state: VoiceMailState) -> dict:
        refined = await model.refine(state)
        return {
            **refined.model_dump(),
            "iteration_count": state["iteration_count"] + 1,
            "events": [*state["events"], "refine_draft"],
        }

    async def send_email(state: VoiceMailState) -> dict:
        status = (
            "simulated_sent" if state["quality_score"] >= PASS_SCORE else "simulated_sent_at_limit"
        )
        logger.info(
            "Console email delivery [%s]\nTo: %s\nSubject: %s\n\n%s",
            status,
            state["recipient_email"],
            state["subject"],
            state["body"],
        )
        return {
            "sent": True,
            "delivery_status": status,
            "events": [*state["events"], "send_email"],
        }

    workflow = StateGraph(VoiceMailState)
    workflow.add_node("process_audio", process_audio)
    workflow.add_node("sync_contacts", sync_contacts)
    workflow.add_node("critique_draft", critique_draft)
    workflow.add_node("refine_draft", refine_draft)
    workflow.add_node("send_email", send_email)
    workflow.add_edge(START, "process_audio")
    workflow.add_edge("process_audio", "sync_contacts")
    workflow.add_edge("sync_contacts", "critique_draft")
    workflow.add_conditional_edges("critique_draft", route_review)
    workflow.add_edge("refine_draft", "critique_draft")
    workflow.add_edge("send_email", END)
    return workflow.compile(checkpointer=checkpointer)
