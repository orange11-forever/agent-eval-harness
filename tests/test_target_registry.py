from __future__ import annotations

import json
from pathlib import Path

import pytest

from backend.app.core.adapters import (
    TargetConfigError,
    TargetNotFoundError,
    load_registry,
)


def test_default_registry_contains_builtins_and_custom_status(monkeypatch):
    monkeypatch.delenv("HARNESS_TARGETS_FILE", raising=False)
    monkeypatch.delenv("HARNESS_AGENT_FACTORY", raising=False)
    reg = load_registry()
    by_id = {t.id: t for t in reg.list_summaries()}
    assert set(by_id) == {"demo", "demo-regression", "custom"}
    assert by_id["demo"].configured is True and by_id["custom"].configured is False
    assert "HARNESS_AGENT_FACTORY" in by_id["custom"].status_hint
    assert reg.resolve_factory("demo")() is not None
    assert reg.resolve_factory("demo-regression")().regression is True
    with pytest.raises(TargetNotFoundError):
        reg.resolve_factory("unknown-agent")


def test_registry_loads_all_three_types_sanitizes_and_reloads(tmp_path, monkeypatch):
    monkeypatch.delenv("MISSING_OPENAI_KEY", raising=False)
    monkeypatch.setenv("HTTP_AUTH_TOK", "Bearer super-secret-hdr")
    path = tmp_path / "targets.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "targets": {
                    "py-bot": {
                        "type": "python",
                        "title": "Py Bot",
                        "factory": "collections:deque",
                        "kwargs": {"maxlen": 2},
                    },
                    "http-bot": {
                        "type": "http",
                        "url": "https://secret.internal/eval",
                        "headers": {"Authorization": "env:HTTP_AUTH_TOK"},
                    },
                    "llm-bot": {
                        "type": "openai_chat",
                        "base_url": "https://api.openai.com/v1",
                        "model": "gpt-4o-mini",
                        "api_key_env": "MISSING_OPENAI_KEY",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    reg = load_registry(path)
    summaries = {t.id: t for t in reg.list_summaries()}
    assert summaries["py-bot"].kind == "python" and summaries["py-bot"].configured is True
    assert summaries["http-bot"].kind == "http" and summaries["http-bot"].configured is True
    assert (
        summaries["llm-bot"].kind == "openai_chat"
        and summaries["llm-bot"].model == "gpt-4o-mini"
    )
    assert (
        summaries["llm-bot"].configured is False
        and "MISSING_OPENAI_KEY" in summaries["llm-bot"].status_hint
    )
    dumped = json.dumps([t.model_dump() for t in reg.list_summaries()])
    assert (
        "secret.internal" not in dumped
        and "super-secret-hdr" not in dumped
        and "collections:deque" not in dumped
    )
    assert reg.resolve_factory("py-bot")().maxlen == 2
    with pytest.raises(ValueError, match="MISSING_OPENAI_KEY"):
        reg.resolve_factory("llm-bot")


def test_registry_custom_override_and_rejects_missing_file_or_reserved_ids(tmp_path):
    with pytest.raises(TargetConfigError):
        load_registry(tmp_path / "does-not-exist.json")
    bad = tmp_path / "bad.json"
    bad.write_text(
        json.dumps(
            {
                "version": 1,
                "targets": {
                    "demo": {"type": "python", "factory": "collections:deque"}
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(TargetConfigError, match="reserved"):
        load_registry(bad)
    override = tmp_path / "override.json"
    override.write_text(
        json.dumps(
            {
                "version": 1,
                "targets": {
                    "custom": {
                        "type": "python",
                        "title": "Custom V2",
                        "factory": "collections:deque",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    reg = load_registry(override)
    custom_entries = [t for t in reg.list_summaries() if t.id == "custom"]
    assert (
        len(custom_entries) == 1
        and custom_entries[0].kind == "python"
        and custom_entries[0].title == "Custom V2"
    )
    assert type(reg.resolve_factory("custom")()).__name__ == "deque"


def test_example_targets_file_is_valid(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("BUSINESS_AGENT_TOKEN", raising=False)
    example_path = Path(__file__).resolve().parents[1] / "targets.example.json"
    reg = load_registry(example_path)
    summaries = {t.id: t for t in reg.list_summaries()}
    assert "support-gpt4o" in summaries
    assert "business-http" in summaries
    assert "local-python" in summaries
    assert summaries["support-gpt4o"].kind == "openai_chat"
    assert summaries["business-http"].kind == "http"
    assert summaries["local-python"].kind == "python"
    assert summaries["local-python"].configured is True
    assert reg.resolve_factory("local-python")().regression is False


def test_registry_validation_and_env_handling(tmp_path, monkeypatch):
    # Reserved demo-regression also rejected
    bad_reserved = tmp_path / "reserved.json"
    bad_reserved.write_text(
        json.dumps(
            {
                "version": 1,
                "targets": {
                    "demo-regression": {"type": "python", "factory": "collections:deque"}
                },
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(TargetConfigError, match="reserved"):
        load_registry(bad_reserved)

    # Invalid target ID
    bad_id = tmp_path / "bad_id.json"
    bad_id.write_text(
        json.dumps(
            {
                "version": 1,
                "targets": {"-bad": {"type": "python", "factory": "collections:deque"}},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(TargetConfigError):
        load_registry(bad_id)

    # Invalid python factory spec
    bad_py = tmp_path / "bad_py.json"
    bad_py.write_text(
        json.dumps(
            {
                "version": 1,
                "targets": {"py-bad": {"type": "python", "factory": "not_valid"}},
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(TargetConfigError):
        load_registry(bad_py)

    # Duplicate JSON keys rejected
    dup = tmp_path / "dup.json"
    dup.write_text(
        '{"version": 1, "targets": {"a": {"type": "python", "factory": "collections:deque"}, "a": {"type": "python", "factory": "collections:deque"}}}',
        encoding="utf-8",
    )
    with pytest.raises(TargetConfigError):
        load_registry(dup)

    # HARNESS_TARGETS_FILE pointing to missing file fails loudly
    monkeypatch.setenv("HARNESS_TARGETS_FILE", str(tmp_path / "missing.json"))
    with pytest.raises(TargetConfigError):
        load_registry()

    # Blank HARNESS_TARGETS_FILE falls back to default builtins + custom
    monkeypatch.setenv("HARNESS_TARGETS_FILE", "   ")
    monkeypatch.setenv("HARNESS_AGENT_FACTORY", "collections:deque")
    reg = load_registry()
    by_id = {t.id: t for t in reg.list_summaries()}
    assert by_id["custom"].configured is True
    assert by_id["custom"].status_hint == ""
    assert type(reg.resolve_factory("custom")()).__name__ == "deque"


def test_registry_loads_utf8_bom_targets_file(tmp_path):
    bom_file = tmp_path / "bom_targets.json"
    payload = json.dumps(
        {
            "version": 1,
            "targets": {
                "bom-py": {
                    "type": "python",
                    "title": "BOM Target",
                    "factory": "collections:deque",
                }
            },
        }
    )
    bom_file.write_bytes(b"\xef\xbb\xbf" + payload.encode("utf-8"))
    reg = load_registry(bom_file)
    by_id = {t.id: t for t in reg.list_summaries()}
    assert by_id["bom-py"].title == "BOM Target"
    assert by_id["bom-py"].configured is True
