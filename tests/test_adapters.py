import pytest

from backend.app.core.adapters import configured_factory


def test_custom_factory_is_chosen_by_operator(monkeypatch):
    monkeypatch.setenv("HARNESS_AGENT_FACTORY", "collections:deque")
    assert type(configured_factory()()).__name__ == "deque"
    monkeypatch.setenv("HARNESS_AGENT_FACTORY", "bogus name")
    with pytest.raises(ValueError, match="module:factory"):
        configured_factory()
