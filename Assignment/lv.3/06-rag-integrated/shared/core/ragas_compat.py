"""선택적 레거시 Vertex 클래스의 존재 검사만 RAGAS와 호환한다."""

import importlib.util
import logging
import sys
from importlib.machinery import ModuleSpec
from types import ModuleType

logger = logging.getLogger(__name__)
LEGACY_VERTEX_MODULE = "langchain_community.chat_models.vertexai"


class _UnavailableChatVertexAI:
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise ImportError("이 호환 클래스는 Vertex AI 제공자를 구현하지 않습니다.")


def ensure_ragas_vertexai_compat() -> bool:
    """정확한 레거시 모듈이 없을 때만 검사 전용 클래스를 설치한다.

    반환값은 이번 호출에서 placeholder를 새로 설치했는지를 나타낸다.
    실제 모듈 또는 이미 로드된 항목을 덮어쓰지 않으며, 부모 패키지나
    다른 의존성의 조회 오류를 잡아서 숨기지 않는다.
    """
    if LEGACY_VERTEX_MODULE in sys.modules:
        return False
    if importlib.util.find_spec(LEGACY_VERTEX_MODULE) is not None:
        return False

    placeholder = ModuleType(
        LEGACY_VERTEX_MODULE,
        "RAGAS isinstance 검사만 지원하는 선택적 레거시 호환 모듈입니다.",
    )
    placeholder.__spec__ = ModuleSpec(LEGACY_VERTEX_MODULE, loader=None)
    placeholder.__package__ = "langchain_community.chat_models"
    placeholder.ChatVertexAI = _UnavailableChatVertexAI
    if sys.modules.setdefault(LEGACY_VERTEX_MODULE, placeholder) is not placeholder:
        return False
    logger.warning(
        "RAGAS optional legacy ChatVertexAI placeholder enabled; Vertex AI is unavailable"
    )
    return True
