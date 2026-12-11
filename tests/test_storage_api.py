import time

from fastapi.testclient import TestClient

from backend.app.main import create_app
from backend.app.models.trace import RunOptions


def wait_for_run(client, run_id):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        response = client.get(f"/api/runs/{run_id}")
        assert response.status_code == 200
        value = response.json()
        if value["status"] not in {"queued", "running"}:
            return value
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} did not finish")


def test_persist_compare_and_replay(tmp_path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'history.db').as_posix()}"
    with TestClient(create_app(database_url=url)) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/runs").json() == []
        complete = []
        for agent in ("demo", "demo-regression"):
            created = client.post("/api/runs", json={"agent": agent, "version": agent})
            assert created.status_code == 202, created.text
            run = wait_for_run(client, created.json()["id"])
            assert run["status"] == "completed", run
            assert run["total_cases"] == run["finished_cases"] == len(run["cases"])
            complete.append(run)

        baseline, candidate = complete
        assert baseline["metrics"]["pass_rate"] == 1
        assert candidate["metrics"]["pass_rate"] < 1
        failed = next(case for case in candidate["cases"] if case["status"] == "failed")
        trace_url = f"/api/runs/{candidate['id']}/cases/{failed['case_id']}"
        trace = client.get(trace_url).json()
        assert trace["steps"] and trace["output"]
        assert any(s["name"] == "tool_accuracy" and not s["passed"] for s in trace["scores"])
        compare = client.get("/api/compare", params={"baseline": baseline["id"], "candidate": candidate["id"]})
        assert compare.status_code == 200
        assert compare.json()["delta"]["pass_rate"] < 0
        assert client.get("/api/runs/unknown").status_code == 404
        assert client.post("/api/runs", json={"concurrency": 0}).status_code == 422
    with TestClient(create_app(database_url=url)) as restarted:
        assert len(restarted.get("/api/runs").json()) == 2
        assert restarted.get(trace_url).json() == trace


def test_history_pages_and_search_include_runs_older_than_the_recent_list():
    with TestClient(create_app(database_url="sqlite+aiosqlite:///:memory:")) as client:
        store = client.app.state.jobs.db

        async def seed():
            oldest = await store.create("history", RunOptions(
                version="Release_%/Legacy", agent="archived-agent", dataset="old-suite",
            ), 1, "0" * 64)
            await store.fail("history", "Interrupted", oldest.id)
            for i in range(50):
                await store.create("history", RunOptions(version=f"Release-{i}"), 1, "1" * 64)
            return oldest.id

        oldest_id = client.portal.call(seed)
        assert len(client.get("/api/runs").json()) == 50
        path = "/api/runs/history"
        response = client.get(path, params={"offset": 50, "limit": 15})
        assert response.status_code == 200
        page = response.json()
        assert page["total"] == 51
        assert [item["id"] for item in page["items"]] == [oldest_id]
        for query in ("rELEase_%", "%", "_", "ARCHIVED-agent", "old-suite", oldest_id):
            filtered = client.get(path, params={"q": query, "status": "failed"}).json()
            assert filtered["total"] == 1
            assert filtered["items"][0]["id"] == oldest_id
        assert client.get(path, params={"q": "%"}).json()["total"] == 1
        selected_page = client.get(path, params={"q": "release", "offset": 50, "limit": 10}).json()
        assert selected_page["total"] == 51
        assert [item["id"] for item in selected_page["items"]] == [oldest_id]
        assert client.get(path, params={"q": "legacy", "status": "active"}).json() == {"items": [], "total": 0}
        assert client.get(path, params={"status": "active", "limit": 1}).json()["total"] == 50
        assert client.get(path, params={"offset": 60}).json() == {"items": [], "total": 51}
        assert client.get(path, params={"offset": -1}).status_code == 422


def test_history_search_preserves_unicode_and_literal_nulls_in_stored_options(tmp_path):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'history.db').as_posix()}"
    with TestClient(create_app(database_url=url)) as client:
        store = client.app.state.jobs.db

        async def seed():
            old = await store.create("history", RunOptions(version="Release CAFÉ /%_\x00After"), 1, "0" * 64)
            await store.create("history", RunOptions(version="Unrelated"), 1, "0" * 64)
            return old.id

        old_id = client.portal.call(seed)

    with TestClient(create_app(database_url=url)) as client:
        queries = ("café", "/%_", "\x00", "after", "_\x00a", "\x00missing")
        matches = {}
        for query in queries:
            response = client.get("/api/runs/history", params={"q": query})
            assert response.status_code == 200, response.text
            page = response.json()
            matches[query] = (page["total"], [item["id"] for item in page["items"]])

    assert matches == {
        "café": (1, [old_id]),
        "/%_": (1, [old_id]),
        "\x00": (1, [old_id]),
        "after": (1, [old_id]),
        "_\x00a": (1, [old_id]),
        "\x00missing": (0, []),
    }
