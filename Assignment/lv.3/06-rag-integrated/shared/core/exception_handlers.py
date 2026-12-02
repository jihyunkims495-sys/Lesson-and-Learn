import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from openai import APIStatusError
from starlette.exceptions import HTTPException

from shared.core.exceptions import SharedException
from shared.core.schemas import APIResponse

logger = logging.getLogger(__name__)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(APIStatusError)
    async def upstream_error(request: Request, exc: APIStatusError):
        code, message, status = "UPSTREAM_ERROR", "모델 제공자의 요청 처리에 실패했습니다.", 502
        if exc.status_code == 403:
            code, message, status = "MODEL_ACCESS_DENIED", "모델 접근 권한을 확인해주세요.", 503
        elif exc.status_code == 401:
            code, message, status = "API_AUTH_ERROR", "모델 제공자의 인증 설정을 확인해주세요.", 503
        elif exc.status_code == 429:
            code, message, status = "API_RATE_LIMIT", "모델 제공자의 사용 한도를 확인해주세요.", 503
        logger.warning("Upstream request failed status=%s code=%s", exc.status_code, code)
        return JSONResponse(
            status_code=status, content=APIResponse.fail(message, code).model_dump(mode="json")
        )

    @app.exception_handler(SharedException)
    async def business_error(request: Request, exc: SharedException):
        return JSONResponse(
            status_code=exc.status_code,
            content=APIResponse.fail(exc.message, exc.code).model_dump(mode="json"),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        details = [
            {"field": ".".join(map(str, e["loc"])), "message": e["msg"], "type": e["type"]}
            for e in exc.errors()
        ]
        return JSONResponse(
            status_code=422,
            content=APIResponse.fail(
                "입력값을 확인해주세요.", "VALIDATION_ERROR", details
            ).model_dump(mode="json"),
        )

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content=APIResponse.fail(str(exc.detail), "HTTP_ERROR").model_dump(mode="json"),
        )

    @app.exception_handler(Exception)
    async def system_error(request: Request, exc: Exception):
        # 예외 원문에는 DB URL이나 요청 내용이 포함될 수 있으므로 타입만 기록합니다.
        logger.error("Unhandled error type=%s", type(exc).__name__)
        return JSONResponse(
            status_code=500,
            content=APIResponse.fail(
                "서버 처리 중 오류가 발생했습니다.", "INTERNAL_SERVER_ERROR"
            ).model_dump(mode="json"),
        )
