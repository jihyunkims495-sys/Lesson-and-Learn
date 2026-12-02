from typing import Any

from pydantic import BaseModel


class APIError(BaseModel):
    code: str
    message: str
    details: list[dict[str, Any]] | None = None


class APIResponse[T](BaseModel):
    success: bool
    data: T | None = None
    error: APIError | None = None

    @classmethod
    def ok(cls, data: T) -> "APIResponse[T]":
        return cls(success=True, data=data)

    @classmethod
    def fail(cls, message: str, code: str = "ERROR", details=None) -> "APIResponse[T]":
        return cls(success=False, error=APIError(code=code, message=message, details=details))
