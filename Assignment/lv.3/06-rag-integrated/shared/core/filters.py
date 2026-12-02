"""PGVector와 메모리 저장소가 공유하는 메타데이터 조건 규격입니다."""

from typing import Any


def metadata_matches(metadata: dict[str, Any], conditions: dict[str, Any] | None) -> bool:
    for field, expected in (conditions or {}).items():
        if field == "$and":
            if not all(metadata_matches(metadata, child) for child in expected):
                return False
            continue
        actual = metadata.get(field)
        if isinstance(expected, dict):
            if set(expected) == {"$eq"}:
                expected = expected["$eq"]
            elif set(expected) == {"$lte"}:
                if actual is None or not isinstance(actual, (int, float)):
                    return False
                if actual > expected["$lte"]:
                    return False
                continue
            else:
                raise ValueError("Unsupported metadata filter")
        if actual != expected:
            return False
    return True
