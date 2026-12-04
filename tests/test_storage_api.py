import time

from fastapi.testclient import TestClient

from backend.app.main import create_app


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
