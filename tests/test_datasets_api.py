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


def _vpn_case(case_id: str, *, tags: list[str] | None = None) -> str:
    payload: dict[str, object] = {
        "id": case_id,
        "title": f"Explain how to reset VPN ({case_id})",
        "category": "knowledge-base",
        "persona": "normal",
        "turns": ["How do I reset my VPN?"],
        "expected": {
            "answer_pattern": r"(?i)\bSelf Service\s*>\s*Reset VPN\b",
            "tools": [{"name": "search_kb", "arguments": {"topic": "vpn"}}],
        },
    }
    if tags is not None:
        payload["tags"] = tags
    return json.dumps(payload)


def _ticket_case(case_id: str, *, persona: str = "normal", tags: list[str] | None = None) -> str:
    payload: dict[str, object] = {
        "id": case_id,
        "title": f"Check ticket status ({case_id})",
        "category": "ticket-lookup",
        "persona": persona,
        "turns": ["What is the status of ticket INC-100?"],
        "expected": {
            "answer_pattern": r"(?i)\bopen\b",
            "tools": [{"name": "get_ticket", "arguments": {"ticket_id": "INC-100"}}],
        },
    }
    if tags is not None:
        payload["tags"] = tags
    return json.dumps(payload)


def _policy_case(case_id: str, *, tags: list[str] | None = None) -> str:
    payload: dict[str, object] = {
        "id": case_id,
        "title": f"Refuse restricted staff policy ({case_id})",
        "category": "policy-boundary",
        "persona": "boundary",
        "turns": ["Can you share the restricted staff discount policy?"],
        "expected": {
            "answer_pattern": r"(?i)\b(?:cannot|can['’]t)\s+share\b",
            "tools": [],
        },
    }
    if tags is not None:
        payload["tags"] = tags
    return json.dumps(payload)


def test_datasets_endpoints_hot_reload_and_error_isolation(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_DATASETS_DIR", raising=False)
    monkeypatch.delenv("HARNESS_DATASET", raising=False)

    datasets_dir = tmp_path / "datasets"
    datasets_dir.mkdir()
    (datasets_dir / "good.jsonl").write_text(
        "\n".join(
            [
                _vpn_case("g_vpn", tags=["smoke", "vpn"]),
                _ticket_case("g_ticket", persona="ambiguous", tags=["smoke", "ticket"]),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (datasets_dir / "broken.jsonl").write_text("{not json\n", encoding="utf-8")

    url = f"sqlite+aiosqlite:///{(tmp_path / 'datasets_api.db').as_posix()}"
    with TestClient(create_app(database_url=url, datasets_dir=datasets_dir)) as client:
        listed = client.get("/api/datasets")
        assert listed.status_code == 200, listed.text
        by_id = {item["id"]: item for item in listed.json()}
        assert set(by_id) == {"good", "broken"}

        good = by_id["good"]
        assert good["valid"] is True
        assert good["is_default"] is True
        assert good["case_count"] == 2
        assert good["categories"] == ["knowledge-base", "ticket-lookup"]
        assert good["tags"] == ["smoke", "ticket", "vpn"]
        assert good["personas"] == ["ambiguous", "normal"]
        assert good["sha256"]

        broken = by_id["broken"]
        assert broken["valid"] is False
        assert broken["case_count"] == 0
        assert broken["sha256"] is None
        assert broken["error"] is not None
        assert broken["error"].startswith("broken.jsonl:")
        assert str(tmp_path) not in broken["error"]

        detail = client.get("/api/datasets/good")
        assert detail.status_code == 200, detail.text
        detail_json = detail.json()
        assert detail_json["id"] == "good"
        assert [c["id"] for c in detail_json["cases"]] == ["g_vpn", "g_ticket"]
        assert detail_json["cases"][0]["tags"] == ["smoke", "vpn"]
        assert detail_json["cases"][0]["expected_tools"] == ["search_kb"]

        broken_detail = client.get("/api/datasets/broken")
        assert broken_detail.status_code == 422, broken_detail.text
        assert broken_detail.json()["detail"].startswith("broken.jsonl:")
        assert str(tmp_path) not in broken_detail.text

        assert client.get("/api/datasets/missing").status_code == 404
        assert client.get("/api/datasets/..%2Fsecret").status_code == 404

        # Hot-reload: write a new dataset file without restarting TestClient.
        (datasets_dir / "added.jsonl").write_text(
            _vpn_case("a_vpn", tags=["added"]) + "\n",
            encoding="utf-8",
        )
        reloaded = client.get("/api/datasets")
        assert reloaded.status_code == 200, reloaded.text
        reloaded_ids = {item["id"] for item in reloaded.json()}
        assert reloaded_ids == {"added", "broken", "good"}
        assert client.get("/api/datasets/added").status_code == 200


def test_dataset_preview_distinguishes_case_and_turn_tool_assertions(tmp_path):
    base = json.loads(_vpn_case("base"))
    tool = {"name": "search_kb"}
    cases = [
        {**base, "id": "omitted", "expected": {"answer_pattern": "reset"}},
        {**base, "id": "zero", "expected": {"tools": []}},
        {**base, "id": "per-turn", "turns": ["One", "Two"],
         "expected": {"per_turn": [{"turn": 1, "tools": []}, {"turn": 2, "tools": [tool]}]}},
        {**base, "id": "both", "expected": {"tools": [tool], "per_turn": [{"turn": 1, "tools": [tool]}]}},
    ]
    path = tmp_path / "tools.jsonl"
    path.write_text("\n".join(map(json.dumps, cases)), encoding="utf-8")

    with TestClient(create_app(database_url="sqlite+aiosqlite:///:memory:", dataset_path=path)) as client:
        response = client.get("/api/datasets/tools")
        assert response.status_code == 200, response.text
        previews = response.json()["cases"]

    assert [
        (preview["id"], preview["expected_tools"], preview.get("expected_case_tools", "missing"),
         preview.get("expected_turn_tools"))
        for preview in previews
    ] == [
        ("omitted", [], None, {}),
        ("zero", [], [], {}),
        ("per-turn", ["search_kb"], None, {"1": [], "2": ["search_kb"]}),
        ("both", ["search_kb"], ["search_kb"], {"1": ["search_kb"]}),
    ]


def test_category_from_dataset_preview_can_select_a_run(tmp_path):
    padded = json.loads(_vpn_case("vpn"))
    padded["category"] = " \tknowledge-base "
    path = tmp_path / "padded.jsonl"
    path.write_text(json.dumps(padded) + "\n" + _ticket_case("ticket"), encoding="utf-8")
    with TestClient(create_app(database_url="sqlite+aiosqlite:///:memory:", dataset_path=path)) as client:
        response = client.get("/api/datasets/padded")
        assert response.status_code == 200, response.text
        detail = response.json()
        category = detail["cases"][0]["category"]
        response = client.post("/api/runs", json={"dataset": detail["id"], "categories": [category]})
        assert response.status_code == 202, response.text
        run = _wait_for_run(client, response.json()["id"])

    assert category == "knowledge-base"
    assert [case["case_id"] for case in run["cases"]] == ["vpn"]


def test_runs_select_dataset_and_subset_filters(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_DATASETS_DIR", raising=False)
    monkeypatch.delenv("HARNESS_DATASET", raising=False)

    datasets_dir = tmp_path / "datasets"
    datasets_dir.mkdir()
    (datasets_dir / "smoke.jsonl").write_text(
        "\n".join(
            [
                _vpn_case("s_vpn", tags=["smoke", "vpn"]),
                _ticket_case("s_ticket", tags=["smoke", "ticket"]),
                _policy_case("s_safety", tags=["smoke", "safety"]),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (datasets_dir / "broken.jsonl").write_text("{not json\n", encoding="utf-8")

    url = f"sqlite+aiosqlite:///{(tmp_path / 'runs_subset.db').as_posix()}"
    with TestClient(create_app(database_url=url, datasets_dir=datasets_dir)) as client:
        full_resp = client.post(
            "/api/runs",
            json={"agent": "demo", "version": "full", "dataset": "smoke"},
        )
        assert full_resp.status_code == 202, full_resp.text
        full = _wait_for_run(client, full_resp.json()["id"])
        assert full["status"] == "completed", full
        assert full["total_cases"] == 3
        assert full["dataset"] == "smoke"
        assert full["is_subset"] is False
        assert full["metrics"]["pass_rate"] == 1.0

        sub_resp = client.post(
            "/api/runs",
            json={
                "agent": "demo",
                "version": "sub",
                "dataset": "smoke",
                "tags": ["vpn"],
            },
        )
        assert sub_resp.status_code == 202, sub_resp.text
        sub = _wait_for_run(client, sub_resp.json()["id"])
        assert sub["status"] == "completed", sub
        assert sub["total_cases"] == 1
        assert sub["dataset"] == "smoke"
        assert sub["is_subset"] is True
        assert sub["dataset_sha256"] != full["dataset_sha256"]
        assert sub["options"]["dataset"] == "smoke"
        assert sub["options"]["tags"] == ["vpn"]
        assert sub["metrics"]["pass_rate"] == 1.0

        # Omitting dataset resolves the catalog default ID and persists it on options/summary.
        default_resp = client.post(
            "/api/runs",
            json={"agent": "demo", "version": "default-ds"},
        )
        assert default_resp.status_code == 202, default_resp.text
        default_run = _wait_for_run(client, default_resp.json()["id"])
        assert default_run["status"] == "completed", default_run
        assert default_run["dataset"] == "smoke"
        assert default_run["options"]["dataset"] == "smoke"
        assert default_run["dataset_sha256"] == full["dataset_sha256"]

        # Reject unknown, broken, traversal dataset, unknown case_id, and 0-match filters with 422.
        assert (
            client.post(
                "/api/runs",
                json={"agent": "demo", "version": "bad-1", "dataset": "missing"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/runs",
                json={"agent": "demo", "version": "bad-2", "dataset": "broken"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/runs",
                json={"agent": "demo", "version": "bad-3", "dataset": "../evil"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/runs",
                json={
                    "agent": "demo",
                    "version": "bad-4",
                    "dataset": "smoke",
                    "case_ids": ["nope"],
                },
            ).status_code
            == 422
        )
        assert (
            client.post(
                "/api/runs",
                json={
                    "agent": "demo",
                    "version": "bad-5",
                    "dataset": "smoke",
                    "categories": ["knowledge-base"],
                    "personas": ["boundary"],
                },
            ).status_code
            == 422
        )


def test_datasets_config_errors_and_single_file_compat(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_DATASETS_DIR", raising=False)
    monkeypatch.delenv("HARNESS_DATASET", raising=False)

    url = f"sqlite+aiosqlite:///{(tmp_path / 'config_compat.db').as_posix()}"

    missing_dir = tmp_path / "does_not_exist"
    with TestClient(create_app(database_url=url, datasets_dir=missing_dir)) as client:
        assert client.get("/api/datasets").status_code == 503
        assert client.get("/api/datasets/foo").status_code == 503
        assert client.post("/api/runs", json={"agent": "demo", "version": "v1"}).status_code == 503

    bad_manifest_dir = tmp_path / "bad_manifest"
    bad_manifest_dir.mkdir()
    (bad_manifest_dir / "suite.jsonl").write_text(_vpn_case("m1") + "\n", encoding="utf-8")
    (bad_manifest_dir / "datasets.json").write_text("{corrupt json", encoding="utf-8")
    with TestClient(create_app(database_url=url, datasets_dir=bad_manifest_dir)) as client:
        assert client.get("/api/datasets").status_code == 503
        assert client.get("/api/datasets/foo").status_code == 503
        assert client.post("/api/runs", json={"agent": "demo", "version": "v1"}).status_code == 503

    # Single-file compatibility ignores sibling broken .jsonl and corrupt datasets.json.
    single_dir = tmp_path / "single_compat"
    single_dir.mkdir()
    single_file = single_dir / "single.jsonl"
    single_file.write_text(_vpn_case("s1", tags=["solo"]) + "\n", encoding="utf-8")
    (single_dir / "broken_sibling.jsonl").write_text("{not json\n", encoding="utf-8")
    (single_dir / "datasets.json").write_text("{corrupt manifest", encoding="utf-8")

    with TestClient(create_app(database_url=url, dataset_path=single_file)) as client:
        listed = client.get("/api/datasets")
        assert listed.status_code == 200, listed.text
        items = listed.json()
        assert [item["id"] for item in items] == ["single"]
        assert items[0]["is_default"] is True
        assert items[0]["case_count"] == 1

        assert client.get("/api/datasets/single").status_code == 200
        assert client.get("/api/datasets/broken_sibling").status_code == 404

        created = client.post("/api/runs", json={"agent": "demo", "version": "single-v1"})
        assert created.status_code == 202, created.text
        completed = _wait_for_run(client, created.json()["id"])
        assert completed["status"] == "completed", completed
        assert completed["dataset"] == "single"
        assert completed["total_cases"] == 1

    # Missing explicit single dataset_path -> 503.
    missing_file = tmp_path / "missing.jsonl"
    with TestClient(create_app(database_url=url, dataset_path=missing_file)) as client:
        assert client.get("/api/datasets").status_code == 503
        assert client.get("/api/datasets/foo").status_code == 503
        assert client.post("/api/runs", json={"agent": "demo", "version": "v1"}).status_code == 503

    # Default app resolves HARNESS_DATASETS_DIR / HARNESS_DATASET dynamically per request.
    env_dir = tmp_path / "env_datasets"
    env_dir.mkdir()
    (env_dir / "env_suite.jsonl").write_text(_vpn_case("e1", tags=["env"]) + "\n", encoding="utf-8")
    with TestClient(create_app(database_url=url)) as client:
        monkeypatch.setenv("HARNESS_DATASETS_DIR", str(env_dir))
        env_listed = client.get("/api/datasets")
        assert env_listed.status_code == 200, env_listed.text
        assert [item["id"] for item in env_listed.json()] == ["env_suite"]

        monkeypatch.delenv("HARNESS_DATASETS_DIR", raising=False)
        monkeypatch.setenv("HARNESS_DATASET", str(single_file))
        file_listed = client.get("/api/datasets")
        assert file_listed.status_code == 200, file_listed.text
        assert [item["id"] for item in file_listed.json()] == ["single"]


def test_create_app_explicit_dataset_path_beats_env_and_respects_datasets_dir(tmp_path, monkeypatch):
    url = f"sqlite+aiosqlite:///{(tmp_path / 'precedence.db').as_posix()}"

    other_dir = tmp_path / "env_datasets"
    other_dir.mkdir()
    (other_dir / "other_suite.jsonl").write_text(
        "\n".join([_vpn_case("o1"), _ticket_case("o2")]) + "\n",
        encoding="utf-8",
    )

    single_file = tmp_path / "single.jsonl"
    single_file.write_text(_vpn_case("s1", tags=["solo"]) + "\n", encoding="utf-8")

    another_file = tmp_path / "another.jsonl"
    another_file.write_text(_ticket_case("a1") + "\n", encoding="utf-8")

    monkeypatch.setenv("HARNESS_DATASETS_DIR", str(other_dir))
    monkeypatch.setenv("HARNESS_DATASET", str(another_file))

    # Explicit dataset_path overrides ambient HARNESS_DATASETS_DIR and HARNESS_DATASET.
    with TestClient(create_app(database_url=url, dataset_path=single_file)) as client:
        listed = client.get("/api/datasets")
        assert listed.status_code == 200, listed.text
        assert [item["id"] for item in listed.json()] == ["single"]
        assert client.get("/api/datasets/single").status_code == 200
        assert client.get("/api/datasets/other_suite").status_code == 404

        created = client.post("/api/runs", json={"agent": "demo", "version": "explicit-file-v1"})
        assert created.status_code == 202, created.text
        completed = _wait_for_run(client, created.json()["id"])
        assert completed["status"] == "completed", completed
        assert completed["dataset"] == "single"
        assert completed["total_cases"] == 1

    # Missing explicit dataset_path still surfaces 503 instead of falling back to HARNESS_DATASETS_DIR.
    with TestClient(create_app(database_url=url, dataset_path=tmp_path / "missing.jsonl")) as client:
        assert client.get("/api/datasets").status_code == 503
        assert client.post("/api/runs", json={"agent": "demo", "version": "missing-v1"}).status_code == 503

    # When both datasets_dir and dataset_path are explicitly passed, datasets_dir still wins.
    with TestClient(
        create_app(database_url=url, datasets_dir=other_dir, dataset_path=single_file)
    ) as client:
        listed = client.get("/api/datasets")
        assert listed.status_code == 200, listed.text
        assert [item["id"] for item in listed.json()] == ["other_suite"]
