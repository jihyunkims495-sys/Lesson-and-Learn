"""Validated model output and graph state."""

from typing import Literal, TypedDict

from pydantic import BaseModel, ConfigDict, EmailStr, Field


class Extraction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    transcript: str = Field(min_length=1, max_length=16000)
    recipient_name: str = Field(min_length=1, max_length=100)
    recipient_email: EmailStr | None = None
    deadline: str | None = Field(default=None, max_length=200)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=12000)


class Draft(BaseModel):
    model_config = ConfigDict(extra="forbid")
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=12000)


class Critique(BaseModel):
    model_config = ConfigDict(extra="forbid")
    score: int = Field(ge=1, le=5)
    feedback: list[str] = Field(max_length=10)


class ProcessRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    audio_path: str = Field(min_length=1, max_length=300)
    thread_id: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,80}$")


class VoiceMailState(TypedDict, total=False):
    audio_path: str
    input_mode: Literal["native_audio", "prepared_draft"]
    run_id: str
    transcript: str
    recipient_name: str
    recipient_email: str | None
    deadline: str | None
    subject: str
    body: str
    contacts_db: dict[str, str]
    quality_score: int
    feedback: list[str]
    iteration_count: int
    review_history: list[dict]
    events: list[str]
    sent: bool
    delivery_status: str
