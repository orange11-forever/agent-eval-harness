import pytest
from pydantic import ValidationError

from backend.app.core.adapters import configured_factory, load_factory
from backend.app.core.runner import Runner
from backend.app.models.trace import RunOptions, TargetSummary


def test_custom_factory_is_chosen_by_operator(monkeypatch):
    monkeypatch.setenv("HARNESS_AGENT_FACTORY", "collections:deque")
    assert type(configured_factory()()).__name__ == "deque"
    monkeypatch.setenv("HARNESS_AGENT_FACTORY", "bogus name")
    with pytest.raises(ValueError, match="module:factory"):
        configured_factory()


def test_load_factory_passes_kwargs_and_validates_spec():
    factory = load_factory("collections:deque", {"maxlen": 3})
    q = factory()
    assert type(q).__name__ == "deque" and q.maxlen == 3
    with pytest.raises(ValueError, match="module:factory"):
        load_factory("os.system")
    with pytest.raises(ValueError, match="could not be imported"):
        load_factory("nonexistent_pkg_xyz:Factory")


def test_run_options_accepts_target_ids_and_runner_requires_factory():
    opts = RunOptions(agent="support-gpt4o.v1")
    assert opts.agent == "support-gpt4o.v1"
    with pytest.raises(ValidationError):
        RunOptions(agent="../evil")
    with pytest.raises(ValueError, match="agent_factory"):
        Runner(opts)
    summary = TargetSummary(id="support-gpt4o", kind="openai_chat", title="GPT-4o", model="gpt-4o-mini")
    assert summary.configured is True and summary.status_hint == ""
