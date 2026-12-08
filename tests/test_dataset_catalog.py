from __future__ import annotations

import asyncio
import json
import os
import sysconfig
from pathlib import Path

import pytest

import backend.app.core.dataset as dataset_mod
import backend.app.core.dataset_catalog as dataset_catalog_mod
from backend.app.core.dataset import DEFAULT_DATASET, read_dataset, resolve_default_datasets_dir
from backend.app.core.dataset_catalog import (
    DatasetConfigError,
    DatasetNotFoundError,
    DatasetValidationError,
    _is_within_dir,
    load_dataset_catalog,
)
from backend.app.core.runner import Runner
from backend.app.models.trace import RunOptions


def _case_line(case_id: str, *, category: str = "kb", persona: str = "normal", tags: list[str] | None = None) -> str:
    payload: dict[str, object] = {
        "id": case_id,
        "title": f"Case {case_id}",
        "category": category,
        "persona": persona,
        "turns": ["How do I reset my VPN?"],
        "expected": {"tools": [{"name": "search_kb", "arguments": {"topic": "vpn"}}]},
    }
    if tags is not None:
        payload["tags"] = tags
    return json.dumps(payload)


def test_default_repo_catalog_and_smoke_runner(monkeypatch):
    monkeypatch.delenv("HARNESS_DATASETS_DIR", raising=False)
    monkeypatch.delenv("HARNESS_DATASET", raising=False)

    catalog = load_dataset_catalog()
    assert catalog.default_id == "golden_cases"

    summaries = {item.id: item for item in catalog.list_summaries()}
    assert {"golden_cases", "smoke_cases"}.issubset(summaries)

    golden = summaries["golden_cases"]
    _, expected_golden_sha = read_dataset(DEFAULT_DATASET)
    assert golden.is_default is True
    assert golden.valid is True
    assert golden.case_count == 6
    assert golden.title == "工单助手黄金集"
    assert golden.description != ""
    assert golden.sha256 == expected_golden_sha

    smoke = summaries["smoke_cases"]
    assert smoke.is_default is False
    assert smoke.valid is True
    assert smoke.case_count == 3
    assert smoke.title == "快速冒烟集"
    assert smoke.categories == ["knowledge-base", "policy-boundary", "ticket-lookup"]
    assert smoke.tags == ["safety", "smoke", "ticket", "vpn"]
    assert smoke.personas == ["boundary", "normal"]

    detail = catalog.get_detail("smoke_cases")
    assert detail.valid is True
    assert len(detail.cases) == 3
    assert [c.id for c in detail.cases] == [
        "smoke_vpn_reset",
        "smoke_ticket_status",
        "smoke_restricted_policy",
    ]

    resolved_id, subset, subset_sha = catalog.load_cases("smoke_cases", tags=["vpn"])
    assert resolved_id == "smoke_cases"
    assert [c.id for c in subset] == ["smoke_vpn_reset"]
    assert subset_sha != smoke.sha256

    full_id, smoke_cases, full_sha = catalog.load_cases("smoke_cases")
    assert full_id == "smoke_cases"
    assert full_sha == smoke.sha256
    results = asyncio.run(
        Runner(RunOptions(agent="demo", dataset="smoke_cases")).run_cases(smoke_cases)
    )
    assert len(results) == 3
    assert all(result.status == "passed" for result in results)


def test_manifest_bom_custom_default_and_config_errors(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_DATASETS_DIR", raising=False)
    monkeypatch.delenv("HARNESS_DATASET", raising=False)

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    with pytest.raises(DatasetConfigError):
        load_dataset_catalog(datasets_dir=empty_dir)

    with pytest.raises(DatasetConfigError):
        load_dataset_catalog(datasets_dir=tmp_path / "does-not-exist")

    ds_dir = tmp_path / "ds"
    ds_dir.mkdir()
    (ds_dir / "alpha.jsonl").write_text(_case_line("a1", tags=["t1"]) + "\n", encoding="utf-8")
    (ds_dir / "beta.jsonl").write_text(_case_line("b1", tags=["t2"]) + "\n", encoding="utf-8")
    manifest = {
        "version": 1,
        "default": "beta",
        "datasets": {
            "beta": {
                "title": "Beta Suite",
                "description": "Custom default suite",
            }
        },
    }
    (ds_dir / "datasets.json").write_bytes(
        b"\xef\xbb\xbf" + json.dumps(manifest).encode("utf-8")
    )

    catalog = load_dataset_catalog(datasets_dir=ds_dir)
    assert catalog.default_id == "beta"
    summaries = catalog.list_summaries()
    assert [s.id for s in summaries] == ["beta", "alpha"]
    assert summaries[0].is_default is True
    assert summaries[0].title == "Beta Suite"
    assert summaries[0].description == "Custom default suite"
    assert summaries[1].is_default is False
    assert summaries[1].title == "alpha"

    # Dangling manifest key
    (ds_dir / "datasets.json").write_text(
        json.dumps({"version": 1, "datasets": {"ghost": {"title": "Ghost"}}}),
        encoding="utf-8",
    )
    with pytest.raises(DatasetConfigError):
        load_dataset_catalog(datasets_dir=ds_dir)

    # Dangling default
    (ds_dir / "datasets.json").write_text(
        json.dumps({"version": 1, "default": "missing", "datasets": {}}),
        encoding="utf-8",
    )
    with pytest.raises(DatasetConfigError):
        load_dataset_catalog(datasets_dir=ds_dir)

    # Invalid dataset ID key in manifest
    (ds_dir / "datasets.json").write_text(
        json.dumps({"version": 1, "datasets": {"../evil": {"title": "Evil"}}}),
        encoding="utf-8",
    )
    with pytest.raises(DatasetConfigError):
        load_dataset_catalog(datasets_dir=ds_dir)

    # Duplicate JSON keys
    (ds_dir / "datasets.json").write_text(
        '{"version": 1, "datasets": {"alpha": {"title": "One"}, "alpha": {"title": "Two"}}}',
        encoding="utf-8",
    )
    with pytest.raises(DatasetConfigError):
        load_dataset_catalog(datasets_dir=ds_dir)

    # Non-finite JSON number / malformed JSON
    (ds_dir / "datasets.json").write_text(
        '{"version": NaN, "datasets": {}}',
        encoding="utf-8",
    )
    with pytest.raises(DatasetConfigError):
        load_dataset_catalog(datasets_dir=ds_dir)

    (ds_dir / "datasets.json").write_text("{broken json", encoding="utf-8")
    with pytest.raises(DatasetConfigError):
        load_dataset_catalog(datasets_dir=ds_dir)


def test_single_file_compatibility_mode_and_precedence(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_DATASETS_DIR", raising=False)
    monkeypatch.delenv("HARNESS_DATASET", raising=False)

    target = tmp_path / "target.jsonl"
    target.write_text(_case_line("c1", tags=["smoke"]) + "\n", encoding="utf-8")
    # Sibling broken files in the same directory MUST be ignored in single-file mode
    (tmp_path / "broken_sibling.jsonl").write_text("{not json\n", encoding="utf-8")
    (tmp_path / "datasets.json").write_text("{corrupt manifest", encoding="utf-8")

    catalog = load_dataset_catalog(default_path=target)
    assert catalog.default_id == "target"
    summaries = catalog.list_summaries()
    assert [s.id for s in summaries] == ["target"]
    assert summaries[0].is_default is True
    assert summaries[0].case_count == 1
    assert catalog.get_detail("target").cases[0].id == "c1"
    with pytest.raises(DatasetNotFoundError):
        catalog.get_detail("broken_sibling")
    with pytest.raises(DatasetNotFoundError):
        catalog.load_cases("broken_sibling")

    # HARNESS_DATASET env fallback
    monkeypatch.setenv("HARNESS_DATASET", str(target))
    env_catalog = load_dataset_catalog()
    assert [s.id for s in env_catalog.list_summaries()] == ["target"]

    # Precedence: HARNESS_DATASETS_DIR beats HARNESS_DATASET and default_path
    dir_mode = tmp_path / "dir_mode"
    dir_mode.mkdir()
    (dir_mode / "suite.jsonl").write_text(_case_line("s1") + "\n", encoding="utf-8")
    monkeypatch.setenv("HARNESS_DATASETS_DIR", str(dir_mode))
    dir_catalog = load_dataset_catalog(default_path=target)
    assert [s.id for s in dir_catalog.list_summaries()] == ["suite"]

    # Explicit datasets_dir beats HARNESS_DATASETS_DIR
    dir_two = tmp_path / "dir_two"
    dir_two.mkdir()
    (dir_two / "other.jsonl").write_text(_case_line("o1") + "\n", encoding="utf-8")
    override_catalog = load_dataset_catalog(datasets_dir=dir_two)
    assert [s.id for s in override_catalog.list_summaries()] == ["other"]

    # Explicit single-file override beats HARNESS_DATASETS_DIR, while explicit datasets_dir beats explicit_file
    explicit_file_catalog = load_dataset_catalog(explicit_file=target)
    assert [s.id for s in explicit_file_catalog.list_summaries()] == ["target"]
    both_catalog = load_dataset_catalog(datasets_dir=dir_two, explicit_file=target)
    assert [s.id for s in both_catalog.list_summaries()] == ["other"]

    monkeypatch.delenv("HARNESS_DATASETS_DIR", raising=False)
    monkeypatch.delenv("HARNESS_DATASET", raising=False)

    # Invalid stem in single-file mode falls back to "default"
    weird_file = tmp_path / "bad name!.jsonl"
    weird_file.write_text(_case_line("w1") + "\n", encoding="utf-8")
    weird_catalog = load_dataset_catalog(default_path=weird_file)
    assert weird_catalog.default_id == "default"
    assert weird_catalog.get_detail("default").cases[0].id == "w1"

    # Missing or corrupt explicit single file raises DatasetConfigError
    with pytest.raises(DatasetConfigError):
        load_dataset_catalog(default_path=tmp_path / "missing.jsonl")
    with pytest.raises(DatasetConfigError):
        load_dataset_catalog(default_path=tmp_path / "broken_sibling.jsonl")


def test_per_file_jsonl_corruption_isolation(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_DATASETS_DIR", raising=False)
    monkeypatch.delenv("HARNESS_DATASET", raising=False)

    mixed_dir = tmp_path / "mixed"
    mixed_dir.mkdir()
    (mixed_dir / "a_bad.jsonl").write_text("{not valid json\n", encoding="utf-8")
    (mixed_dir / "b_ok.jsonl").write_text(_case_line("ok1") + "\n", encoding="utf-8")

    catalog = load_dataset_catalog(datasets_dir=mixed_dir)
    # Default picks first valid dataset alphabetically when no golden_cases or manifest default
    assert catalog.default_id == "b_ok"

    summaries = {item.id: item for item in catalog.list_summaries()}
    assert set(summaries) == {"a_bad", "b_ok"}
    assert summaries["b_ok"].valid is True
    assert summaries["b_ok"].case_count == 1
    assert summaries["a_bad"].valid is False
    assert summaries["a_bad"].case_count == 0
    assert summaries["a_bad"].sha256 is None
    assert summaries["a_bad"].error is not None
    assert summaries["a_bad"].error.startswith("a_bad.jsonl:")
    assert str(tmp_path) not in summaries["a_bad"].error

    with pytest.raises(DatasetValidationError) as detail_exc:
        catalog.get_detail("a_bad")
    assert str(detail_exc.value).startswith("a_bad.jsonl:")
    assert str(tmp_path) not in str(detail_exc.value)

    with pytest.raises(DatasetValidationError) as load_exc:
        catalog.load_cases("a_bad")
    assert str(load_exc.value).startswith("a_bad.jsonl:")
    assert str(tmp_path) not in str(load_exc.value)

    resolved_id, cases, _ = catalog.load_cases("b_ok")
    assert resolved_id == "b_ok" and [c.id for c in cases] == ["ok1"]

    # Directory where ALL .jsonl files are invalid still returns summaries and fails on load_cases
    all_bad = tmp_path / "all_bad"
    all_bad.mkdir()
    (all_bad / "z_bad.jsonl").write_text("\n", encoding="utf-8")
    (all_bad / "a_bad.jsonl").write_bytes(b"\xff\xfe\xfd")

    bad_catalog = load_dataset_catalog(datasets_dir=all_bad)
    assert bad_catalog.default_id == "a_bad"
    bad_summaries = bad_catalog.list_summaries()
    assert [s.id for s in bad_summaries] == ["a_bad", "z_bad"]
    assert all(not s.valid for s in bad_summaries)
    assert bad_summaries[0].error.startswith("a_bad.jsonl:")
    assert bad_summaries[1].error.startswith("z_bad.jsonl:")
    assert all(str(tmp_path) not in (s.error or "") for s in bad_summaries)

    with pytest.raises(DatasetValidationError):
        bad_catalog.load_cases()
    with pytest.raises(DatasetValidationError):
        bad_catalog.get_detail("z_bad")


def test_security_invalid_stems_traversal_and_containment(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_DATASETS_DIR", raising=False)
    monkeypatch.delenv("HARNESS_DATASET", raising=False)

    ds_dir = tmp_path / "datasets"
    ds_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    (ds_dir / "ok.jsonl").write_text(_case_line("ok1") + "\n", encoding="utf-8")
    (ds_dir / ".hidden.jsonl").write_text(_case_line("h1") + "\n", encoding="utf-8")
    (ds_dir / "bad name!.jsonl").write_text(_case_line("b1") + "\n", encoding="utf-8")
    (ds_dir / "subdir.jsonl").mkdir()

    assert _is_within_dir(ds_dir / "ok.jsonl", ds_dir) is True
    assert _is_within_dir(ds_dir, ds_dir) is False
    assert _is_within_dir(outside / "secret.jsonl", ds_dir) is False
    assert _is_within_dir(ds_dir / ".." / "outside" / "secret.jsonl", ds_dir) is False

    catalog = load_dataset_catalog(datasets_dir=ds_dir)
    assert [s.id for s in catalog.list_summaries()] == ["ok"]

    for bad_id in ("", "../escape", "..\\escape", ".hidden", "bad name!", "ok\n", "missing"):
        with pytest.raises(DatasetNotFoundError):
            catalog.get_detail(bad_id)
        with pytest.raises(DatasetNotFoundError):
            catalog.load_cases(bad_id)


def test_out_of_bounds_symlinks_rejected(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_DATASETS_DIR", raising=False)
    monkeypatch.delenv("HARNESS_DATASET", raising=False)

    ds_dir = tmp_path / "datasets"
    ds_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()

    (ds_dir / "ok.jsonl").write_text(_case_line("ok1") + "\n", encoding="utf-8")
    outside_jsonl = outside / "secret.jsonl"
    outside_jsonl.write_text(_case_line("sec1") + "\n", encoding="utf-8")
    outside_manifest = outside / "datasets.json"
    outside_manifest.write_text(json.dumps({"version": 1, "datasets": {}}), encoding="utf-8")

    try:
        os.symlink(outside_jsonl, ds_dir / "escape.jsonl")
    except OSError as exc:
        pytest.skip(f"OS does not permit symlink creation in test environment: {exc}")

    catalog = load_dataset_catalog(datasets_dir=ds_dir)
    assert [s.id for s in catalog.list_summaries()] == ["ok"]
    with pytest.raises(DatasetNotFoundError):
        catalog.get_detail("escape")
    with pytest.raises(DatasetNotFoundError):
        catalog.load_cases("escape")

    os.symlink(outside_manifest, ds_dir / "datasets.json")
    with pytest.raises(DatasetConfigError):
        load_dataset_catalog(datasets_dir=ds_dir)


def test_containment_enforcement_and_golden_default_priority(tmp_path, monkeypatch):
    monkeypatch.delenv("HARNESS_DATASETS_DIR", raising=False)
    monkeypatch.delenv("HARNESS_DATASET", raising=False)

    ds_dir = tmp_path / "datasets"
    ds_dir.mkdir()
    (ds_dir / "aaa.jsonl").write_text(_case_line("a1") + "\n", encoding="utf-8")
    (ds_dir / "golden_cases.jsonl").write_text(_case_line("g1") + "\n", encoding="utf-8")
    (ds_dir / "escape.jsonl").write_text(_case_line("e1") + "\n", encoding="utf-8")

    # Without manifest, "golden_cases" beats alphabetically earlier "aaa"
    base_catalog = load_dataset_catalog(datasets_dir=ds_dir)
    assert base_catalog.default_id == "golden_cases"

    real_within = dataset_catalog_mod._is_within_dir
    monkeypatch.setattr(
        dataset_catalog_mod,
        "_is_within_dir",
        lambda path, root: False if path.name == "escape.jsonl" else real_within(path, root),
    )
    filtered_catalog = load_dataset_catalog(datasets_dir=ds_dir)
    assert [s.id for s in filtered_catalog.list_summaries()] == ["golden_cases", "aaa"]
    with pytest.raises(DatasetNotFoundError):
        filtered_catalog.get_detail("escape")
    with pytest.raises(DatasetNotFoundError):
        filtered_catalog.load_cases("escape")

    # Manifest escaping directory raises DatasetConfigError
    (ds_dir / "datasets.json").write_text(json.dumps({"version": 1, "datasets": {}}), encoding="utf-8")
    monkeypatch.setattr(
        dataset_catalog_mod,
        "_is_within_dir",
        lambda path, root: False if path.name == "datasets.json" else real_within(path, root),
    )
    with pytest.raises(DatasetConfigError):
        load_dataset_catalog(datasets_dir=ds_dir)


def test_resolve_default_datasets_dir_fallback_order(tmp_path, monkeypatch):
    # 1. Repo dir containing golden_cases.jsonl wins first
    repo_datasets = resolve_default_datasets_dir()
    assert repo_datasets.is_dir() and (repo_datasets / "golden_cases.jsonl").is_file()

    # Simulate non-editable install where module __file__ has no repo datasets/
    fake_pkg_file = tmp_path / "site-packages" / "backend" / "app" / "core" / "dataset.py"
    fake_pkg_file.parent.mkdir(parents=True)
    monkeypatch.setattr(dataset_mod, "__file__", str(fake_pkg_file))

    cwd_dir = tmp_path / "workdir"
    (cwd_dir / "datasets").mkdir(parents=True)
    (cwd_dir / "datasets" / "golden_cases.jsonl").write_text(_case_line("cwd1") + "\n", encoding="utf-8")
    monkeypatch.chdir(cwd_dir)
    assert resolve_default_datasets_dir() == cwd_dir / "datasets"

    # When CWD doesn't have datasets/golden_cases.jsonl, fall back to sysconfig data share dir
    empty_cwd = tmp_path / "empty_cwd"
    empty_cwd.mkdir()
    monkeypatch.chdir(empty_cwd)
    fake_data = tmp_path / "python-data"
    wheel_share = fake_data / "share" / "agent-eval-harness"
    wheel_share.mkdir(parents=True)
    (wheel_share / "golden_cases.jsonl").write_text(_case_line("wheel1") + "\n", encoding="utf-8")
    monkeypatch.setattr(sysconfig, "get_path", lambda name, *a, **kw: str(fake_data) if name == "data" else "")
    assert resolve_default_datasets_dir() == wheel_share
