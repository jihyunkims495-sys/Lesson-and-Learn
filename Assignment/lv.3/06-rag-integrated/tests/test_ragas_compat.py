import importlib
import sys
from importlib.machinery import ModuleSpec
from types import ModuleType

import pytest

from shared.core import ragas_compat


@pytest.fixture
def absent_legacy_module(monkeypatch):
    name = ragas_compat.LEGACY_VERTEX_MODULE
    monkeypatch.delitem(sys.modules, name, raising=False)
    try:
        yield name
    finally:
        # The guard inserts directly into sys.modules; remove that insertion
        # before monkeypatch restores any module loaded before this test.
        sys.modules.pop(name, None)


def test_available_vertex_module_is_not_stubbed(monkeypatch, absent_legacy_module):
    name = absent_legacy_module
    monkeypatch.setattr(
        ragas_compat.importlib.util, "find_spec", lambda module: ModuleSpec(module, loader=None)
    )
    assert ragas_compat.ensure_ragas_vertexai_compat() is False
    assert name not in sys.modules


def test_guard_matches_current_environment_module_availability(absent_legacy_module):
    name = absent_legacy_module
    available = importlib.util.find_spec(name) is not None
    assert ragas_compat.ensure_ragas_vertexai_compat() is (not available)
    assert (name in sys.modules) is (not available)


def test_genuinely_missing_legacy_module_gets_isolated_placeholder(
    monkeypatch, caplog, absent_legacy_module
):
    name = absent_legacy_module
    monkeypatch.setattr(ragas_compat.importlib.util, "find_spec", lambda module: None)
    assert ragas_compat.ensure_ragas_vertexai_compat() is True
    placeholder = importlib.import_module(name)
    assert placeholder.__spec__.name == name
    assert isinstance(object(), placeholder.ChatVertexAI) is False
    with pytest.raises(ImportError, match="Vertex AI"):
        placeholder.ChatVertexAI()
    assert ragas_compat.ensure_ragas_vertexai_compat() is False
    assert sys.modules[name] is placeholder
    assert "placeholder enabled" in caplog.text


def test_existing_loaded_module_is_never_replaced(monkeypatch):
    name = ragas_compat.LEGACY_VERTEX_MODULE
    existing = ModuleType(name)
    existing.marker = object()
    monkeypatch.setitem(sys.modules, name, existing)

    def lookup_must_not_run(module):
        raise AssertionError("이미 로드한 모듈을 다시 조회하면 안 됩니다.")

    monkeypatch.setattr(ragas_compat.importlib.util, "find_spec", lookup_must_not_run)
    assert ragas_compat.ensure_ragas_vertexai_compat() is False
    assert sys.modules[name] is existing


@pytest.mark.parametrize("missing_dependency", ["google.auth", "langchain_community"])
def test_dependency_lookup_errors_propagate_without_installing_stub(
    monkeypatch, missing_dependency, absent_legacy_module
):
    name = absent_legacy_module

    def missing_dependency_error(module):
        raise ModuleNotFoundError("missing dependency", name=missing_dependency)

    monkeypatch.setattr(ragas_compat.importlib.util, "find_spec", missing_dependency_error)
    with pytest.raises(ModuleNotFoundError) as captured:
        ragas_compat.ensure_ragas_vertexai_compat()
    assert captured.value.name == missing_dependency
    assert name not in sys.modules
