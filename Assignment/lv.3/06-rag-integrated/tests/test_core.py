from fastapi.testclient import TestClient
from httpx import Request, Response
from openai import PermissionDeniedError

from shared.core.bootstrap import ensure_sample_data
from shared.core.exceptions import SharedException
from shared.core.schemas import APIResponse
from src.main import create_app


def test_standard_response():
    assert APIResponse[int].ok(42).model_dump() == {"success": True, "data": 42, "error": None}
    assert APIResponse.fail("bad", "BAD").error.code == "BAD"


def test_three_error_levels_and_no_exception_leak():
    app = create_app()

    @app.get("/test/business")
    def business():
        raise SharedException("허용되지 않은 상태입니다.", "CONFLICT", 409)

    @app.get("/test/system")
    def system():
        raise RuntimeError("this sensitive detail must never appear")

    client = TestClient(app, raise_server_exceptions=False)
    invalid = client.post("/v1/chatbot/ask", json={"question": ""})
    assert invalid.status_code == 422
    assert invalid.json()["error"]["code"] == "VALIDATION_ERROR"
    assert invalid.json()["error"]["details"][0]["field"] == "body.question"
    conflict = client.get("/test/business")
    assert conflict.status_code == 409
    assert conflict.json()["error"]["code"] == "CONFLICT"
    failure = client.get("/test/system")
    assert failure.status_code == 500
    assert "sensitive" not in failure.text
    assert client.get("/missing").json()["success"] is False


def test_bootstrap_does_not_overwrite(monkeypatch, tmp_path):
    from types import SimpleNamespace

    monkeypatch.setattr(
        "shared.core.bootstrap.get_settings", lambda: SimpleNamespace(data_dir=tmp_path)
    )
    ensure_sample_data()
    assert (tmp_path / "company_policy.txt").is_file()
    (tmp_path / "policies.json").write_text("[]", encoding="utf-8")
    ensure_sample_data()
    assert (tmp_path / "policies.json").read_text(encoding="utf-8") == "[]"


def test_provider_permission_error_uses_safe_standard_response():
    app = create_app()

    @app.get("/test/provider")
    def provider():
        raise PermissionDeniedError(
            "sensitive-provider-project-detail",
            response=Response(403, request=Request("POST", "https://api.example.test/chat")),
            body={"detail": "sensitive-provider-project-detail"},
        )

    client = TestClient(app, raise_server_exceptions=False)
    result = client.get("/test/provider")
    assert result.status_code == 503
    assert result.json()["error"]["code"] == "MODEL_ACCESS_DENIED"
    assert "sensitive-provider" not in result.text
