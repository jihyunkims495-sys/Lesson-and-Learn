"""Explicit HTTP smoke test using Gemini audio and OpenAI review/refinement."""

import argparse
import json
from pathlib import Path
from uuid import uuid4

import httpx


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Allow an actual model request")
    parser.add_argument("--url", default="http://127.0.0.1:8015")
    parser.add_argument("--audio", type=Path, default=Path("uploads/demo-voice.wav"))
    args = parser.parse_args()
    if not args.live:
        parser.error("Pass --live to authorize this smoke test's model request.")
    thread_id = "live-" + uuid4().hex[:16]
    with httpx.Client(base_url=args.url, timeout=180, trust_env=False) as client:
        with args.audio.open("rb") as audio:
            uploaded = client.post(
                "/v1/voice-mail/upload", files={"file": (args.audio.name, audio, "audio/wav")}
            )
        uploaded.raise_for_status()
        response = client.post(
            "/v1/voice-mail/process",
            json={"audio_path": uploaded.json()["audio_path"], "thread_id": thread_id},
        )
        if response.status_code != 200:
            raise SystemExit(
                f"Process failed: HTTP {response.status_code}; {response.json()['detail']}"
            )
        state = response.json()["state"]
        assert state["sent"] is True
        assert state["transcript"] and state["subject"] and state["body"]
        assert state["recipient_email"] and state["contacts_db"]
        assert 0 <= state["iteration_count"] <= 2
        assert 1 <= state["quality_score"] <= 5
        history = client.get(f"/v1/voice-mail/{thread_id}/history")
        history.raise_for_status()
        assert history.json()["state"]["run_id"] == state["run_id"]
        assert len(history.json()["snapshots"]) >= 5
        print(
            json.dumps(
                {
                    "thread_id": thread_id,
                    "delivery_status": state["delivery_status"],
                    "recipient": state["recipient_email"],
                    "deadline": state["deadline"],
                    "quality_score": state["quality_score"],
                    "refinements": state["iteration_count"],
                    "review_scores": [review["score"] for review in state["review_history"]],
                    "node_events": state["events"],
                    "input_mode": state.get("input_mode"),
                    "checkpoints": len(history.json()["snapshots"]),
                    "transcript": state["transcript"],
                    "subject": state["subject"],
                    "body": state["body"],
                },
                ensure_ascii=False,
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
