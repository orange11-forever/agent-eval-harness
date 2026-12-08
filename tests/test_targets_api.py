from __future__ import annotations

import json
import time

from fastapi.testclient import TestClient

from backend.app.main import create_app


def _wait_for_run(client: TestClient, run_id: str) -> dict:
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200
        value = response.json()
        if value["status"] not in {"queued", "running"}:
            return value
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} did not finish")


def test_targets_endpoint_hot_reload_and_sanitization(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_TARGETS_FILE", raising=False)
    monkeypatch.delenv("HARNESS_AGENT_FACTORY", raising=False)
    monkeypatch.setenv("API_HTTP_TOK", "Bearer super-secret-xyz")
    monkeypatch.delenv("MISSING_API_OPENAI_KEY", raising=False)

    targets_file = tmp_path / "targets.json"
    payload = {
        "version": 1,
        "targets": {
            "py-demo": {
                "type": "python",
                "title": "Python Demo",
                "description": "In-process demo agent",
                "factory": "backend.app.demo_agent:DemoAgent",
            },
            "http-target": {
                "type": "http",
                "title": "HTTP Agent",
                "url": "https://secret.internal/eval",
                "headers": {"Authorization": "env:API_HTTP_TOK"},
            },
            "llm-unconfigured": {
                "type": "openai_chat",
                "title": "LLM Target",
                "base_url": "https://api.openai.com/v1",
                "model": "gpt-4o-mini",
                "api_key_env": "MISSING_API_OPENAI_KEY",
            },
        },
    }
    targets_file.write_text(json.dumps(payload), encoding="utf-8")

    url = f"sqlite+aiosqlite:///{(tmp_path / 'targets.db').as_posix()}"
    with TestClient(create_app(database_url=url, targets_path=targets_file)) as client:
        resp = client.get("/api/targets")
        assert resp.status_code == 200, resp.text
        items = resp.json()
        by_id = {item["id"]: item for item in items}

        assert {"demo", "demo-regression", "custom", "py-demo", "http-target", "llm-unconfigured"} <= set(by_id)
        assert by_id["py-demo"]["kind"] == "python"
        assert by_id["py-demo"]["configured"] is True
        assert by_id["http-target"]["kind"] == "http"
        assert by_id["http-target"]["configured"] is True
        assert by_id["llm-unconfigured"]["kind"] == "openai_chat"
        assert by_id["llm-unconfigured"]["model"] == "gpt-4o-mini"
        assert by_id["llm-unconfigured"]["configured"] is False
        assert "MISSING_API_OPENAI_KEY" in by_id["llm-unconfigured"]["status_hint"]

        body_text = resp.text
        assert "super-secret-xyz" not in body_text
        assert "secret.internal" not in body_text
        assert "DemoAgent" not in body_text

        # Hot-reload: edit targets.json on disk without restarting TestClient.
        payload["targets"]["py-regression"] = {
            "type": "python",
            "title": "Python Regression",
            "factory": "backend.app.demo_agent:DemoAgent",
            "kwargs": {"regression": True},
        }
        targets_file.write_text(json.dumps(payload), encoding="utf-8")

        reloaded = client.get("/api/targets")
        assert reloaded.status_code == 200, reloaded.text
        reloaded_ids = {item["id"] for item in reloaded.json()}
        assert "py-regression" in reloaded_ids


def test_runs_resolve_registered_targets_and_reject_invalid(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_TARGETS_FILE", raising=False)
    monkeypatch.delenv("MISSING_API_OPENAI_KEY", raising=False)

    targets_file = tmp_path / "targets.json"
    targets_file.write_text(
        json.dumps(
            {
                "version": 1,
                "targets": {
                    "py-demo": {
                        "type": "python",
                        "factory": "backend.app.demo_agent:DemoAgent",
                    },
                    "llm-unconfigured": {
                        "type": "openai_chat",
                        "base_url": "https://api.openai.com/v1",
                        "model": "gpt-4o-mini",
                        "api_key_env": "MISSING_API_OPENAI_KEY",
                    },
                },
            }
        ),
        encoding="utf-8",
    )

    url = f"sqlite+aiosqlite:///{(tmp_path / 'runs.db').as_posix()}"
    with TestClient(create_app(database_url=url, targets_path=targets_file)) as client:
        created = client.post("/api/runs", json={"agent": "py-demo", "version": "py-v1"})
        assert created.status_code == 202, created.text
        completed = _wait_for_run(client, created.json()["id"])
        assert completed["status"] == "completed", completed
        assert completed["metrics"]["pass_rate"] == 1.0

        unknown = client.post("/api/runs", json={"agent": "unknown-target", "version": "u1"})
        assert unknown.status_code == 422, unknown.text

        unconfigured = client.post("/api/runs", json={"agent": "llm-unconfigured", "version": "l1"})
        assert unconfigured.status_code == 422, unconfigured.text
        assert "MISSING_API_OPENAI_KEY" in unconfigured.json()["detail"]

        # Corrupt targets.json -> 503 on both GET /api/targets and POST /api/runs.
        targets_file.write_text("{corrupt json", encoding="utf-8")
        assert client.get("/api/targets").status_code == 503
        assert client.post("/api/runs", json={"agent": "py-demo", "version": "py-v1"}).status_code == 503

    # Missing targets.json -> 503 on both GET /api/targets and POST /api/runs.
    missing_file = tmp_path / "does-not-exist.json"
    with TestClient(create_app(database_url=url, targets_path=missing_file)) as missing_client:
        assert missing_client.get("/api/targets").status_code == 503
        assert missing_client.post("/api/runs", json={"agent": "demo", "version": "d1"}).status_code == 503


def test_targets_endpoint_falls_back_to_harness_targets_file_env(tmp_path, monkeypatch):
    targets_file = tmp_path / "env_targets.json"
    targets_file.write_text(
        json.dumps(
            {
                "version": 1,
                "targets": {
                    "env-demo": {
                        "type": "python",
                        "title": "Env Demo",
                        "factory": "backend.app.demo_agent:DemoAgent",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("HARNESS_TARGETS_FILE", str(targets_file))
    monkeypatch.delenv("HARNESS_AGENT_FACTORY", raising=False)

    url = f"sqlite+aiosqlite:///{(tmp_path / 'env.db').as_posix()}"
    with TestClient(create_app(database_url=url)) as client:
        resp = client.get("/api/targets")
        assert resp.status_code == 200, resp.text
        ids = {item["id"] for item in resp.json()}
        assert "env-demo" in ids

        assert client.post("/api/runs", json={"agent": "custom", "version": "c0"}).status_code == 422
        monkeypatch.setenv("HARNESS_AGENT_FACTORY", "backend.app.demo_agent:DemoAgent")
        created = client.post("/api/runs", json={"agent": "custom", "version": "c1"})
        assert created.status_code == 202, created.text
        completed = _wait_for_run(client, created.json()["id"])
        assert completed["status"] == "completed", completed
        assert completed["metrics"]["pass_rate"] == 1.0

