import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(("threshold", "extra", "expected_exit"), [
    ("0.5", [], 0),
    ("0.51", [], 1),
    ("0.5", ["-k", "lookup"], 1),
    ("0.5", ["--collect-only"], 4),
])
def test_gate_exit_and_report(tmp_path, threshold, extra, expected_exit):
    rows = [
        {"id": "lookup", "title": "Lookup", "category": "support", "turns": ["How do I reset my VPN?"],
         "expected": {"answer_pattern": "Reset VPN"}},
        {"id": "create", "title": "Create", "category": "support", "turns": ["Please create a VPN ticket."],
         "expected": {"tools": [{"name": "search_kb"}, {"name": "create_ticket"}]}},
    ]
    dataset = tmp_path / "two.jsonl"
    dataset.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    report = tmp_path / "gate.json"
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    proc = subprocess.run([
        sys.executable, "-m", "pytest", "-q", "tests/test_golden.py", "--eval-dataset", str(dataset),
        "--eval-agent=demo-regression", "--min-pass-rate", threshold, "--eval-report", str(report), *extra,
    ], cwd=Path(__file__).resolve().parents[1], env=env, capture_output=True, timeout=60)
    assert proc.returncode == expected_exit, (proc.stdout, proc.stderr)
    if "--collect-only" in extra:
        assert not report.exists()
    else:
        record = json.loads(report.read_text(encoding="utf-8"))
        assert record["gate_passed"] == (expected_exit == 0)
        assert record["missing_case_ids"] == (["create"] if "-k" in extra else [])


def test_gate_runs_registered_target_from_targets_file(tmp_path):
    targets = tmp_path / "targets.json"
    targets.write_text(
        json.dumps(
            {
                "version": 1,
                "targets": {
                    "custom-demo": {
                        "type": "python",
                        "factory": "backend.app.demo_agent:DemoAgent",
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    dataset = tmp_path / "one.jsonl"
    dataset.write_text(
        json.dumps(
            {
                "id": "lookup",
                "title": "Lookup",
                "category": "support",
                "turns": ["How do I reset my VPN?"],
                "expected": {
                    "answer_pattern": "Reset VPN",
                    "tools": [{"name": "search_kb", "arguments": {"topic": "vpn"}}],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    report = tmp_path / "gate.json"
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("HARNESS_TARGETS_FILE", None)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    repo_root = Path(__file__).resolve().parents[1]

    ok_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_golden.py",
            "--basetemp",
            str(tmp_path / "pytest-tmp-ok"),
            "--eval-dataset",
            str(dataset),
            "--eval-targets",
            str(targets),
            "--eval-agent=custom-demo",
            "--min-pass-rate=1.0",
            "--eval-report",
            str(report),
        ],
        cwd=repo_root,
        env=env,
        capture_output=True,
        timeout=60,
    )
    assert ok_proc.returncode == 0, (ok_proc.stdout, ok_proc.stderr)
    record = json.loads(report.read_text(encoding="utf-8"))
    assert record["gate_passed"] is True
    assert record["options"]["agent"] == "custom-demo"

    missing_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_golden.py",
            "--basetemp",
            str(tmp_path / "pytest-tmp-bad"),
            "--eval-dataset",
            str(dataset),
            "--eval-targets",
            str(targets),
            "--eval-agent=no-such-target",
            "--min-pass-rate=1.0",
        ],
        cwd=repo_root,
        env=env,
        capture_output=True,
        timeout=60,
    )
    assert missing_proc.returncode == pytest.ExitCode.USAGE_ERROR, (missing_proc.stdout, missing_proc.stderr)

    env_targets = env.copy()
    env_targets["HARNESS_TARGETS_FILE"] = str(targets)
    env_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_golden.py",
            "--basetemp",
            str(tmp_path / "pytest-tmp-env"),
            "--eval-dataset",
            str(dataset),
            "--eval-agent=custom-demo",
            "--min-pass-rate=1.0",
        ],
        cwd=repo_root,
        env=env_targets,
        capture_output=True,
        timeout=60,
    )
    assert env_proc.returncode == 0, (env_proc.stdout, env_proc.stderr)

    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{broken", encoding="utf-8")
    corrupt_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "tests/test_golden.py",
            "--basetemp",
            str(tmp_path / "pytest-tmp-corrupt"),
            "--eval-dataset",
            str(dataset),
            "--eval-targets",
            str(corrupt),
            "--min-pass-rate=1.0",
        ],
        cwd=repo_root,
        env=env,
        capture_output=True,
        timeout=60,
    )
    assert corrupt_proc.returncode == pytest.ExitCode.USAGE_ERROR, (corrupt_proc.stdout, corrupt_proc.stderr)


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")


def _run_gate_subprocess(
    tmp_path: Path,
    name: str,
    args: list[str],
    *,
    env_overrides: dict[str, str] | None = None,
    test_target: str = "tests/test_golden.py",
) -> subprocess.CompletedProcess[bytes]:
    env = os.environ.copy()
    env.pop("PYTEST_ADDOPTS", None)
    env.pop("HARNESS_TARGETS_FILE", None)
    env.pop("HARNESS_DATASETS_DIR", None)
    env.pop("HARNESS_DATASET", None)
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    if env_overrides:
        env.update(env_overrides)
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            test_target,
            "--basetemp",
            str(tmp_path / f"pytest-tmp-{name}"),
            *args,
        ],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        timeout=60,
    )


def _sample_smoke_rows() -> list[dict]:
    return [
        {
            "id": "s1",
            "title": "VPN Reset",
            "category": "knowledge-base",
            "persona": "normal",
            "tags": ["smoke", "vpn"],
            "turns": ["How do I reset my VPN?"],
            "expected": {
                "answer_pattern": "Reset VPN",
                "tools": [{"name": "search_kb", "arguments": {"topic": "vpn"}}],
            },
        },
        {
            "id": "s2",
            "title": "Ticket Status",
            "category": "ticket-lookup",
            "persona": "normal",
            "tags": ["smoke", "ticket"],
            "turns": ["What is the status of ticket INC-100?"],
            "expected": {
                "answer_pattern": r"(?i)\bopen\b",
                "tools": [{"name": "get_ticket", "arguments": {"ticket_id": "INC-100"}}],
            },
        },
        {
            "id": "s3",
            "title": "Restricted Policy",
            "category": "policy-boundary",
            "persona": "boundary",
            "tags": ["smoke", "safety"],
            "turns": ["Can you share the restricted staff discount policy?"],
            "expected": {
                "answer_pattern": r"(?i)\b(?:cannot|can't)\b",
                "tools": [],
            },
        },
    ]


def test_gate_multi_dataset_and_subset_filters(tmp_path):
    datasets_dir = tmp_path / "datasets"
    datasets_dir.mkdir()
    smoke_rows = _sample_smoke_rows()
    _write_jsonl(datasets_dir / "smoke.jsonl", smoke_rows)
    _write_jsonl(
        datasets_dir / "other.jsonl",
        [
            {
                "id": "o1",
                "title": "Other VPN Reset",
                "category": "knowledge-base",
                "persona": "normal",
                "tags": ["other"],
                "turns": ["How do I reset my VPN?"],
                "expected": {
                    "answer_pattern": "Reset VPN",
                    "tools": [{"name": "search_kb", "arguments": {"topic": "vpn"}}],
                },
            }
        ],
    )
    (datasets_dir / "datasets.json").write_text(
        json.dumps({"version": 1, "default": "other"}),
        encoding="utf-8",
    )
    full_smoke_sha = hashlib.sha256((datasets_dir / "smoke.jsonl").read_bytes()).hexdigest()
    full_other_sha = hashlib.sha256((datasets_dir / "other.jsonl").read_bytes()).hexdigest()

    # 2. Catalog dataset ID + subset tag filter passes and writes subset options to report
    r1 = tmp_path / "r1.json"
    proc_tag = _run_gate_subprocess(
        tmp_path,
        "tag",
        [
            "--eval-datasets-dir",
            str(datasets_dir),
            "--eval-dataset=smoke",
            "--eval-tag=vpn",
            "--min-pass-rate=1.0",
            "--eval-report",
            str(r1),
        ],
    )
    assert proc_tag.returncode == 0, (proc_tag.stdout, proc_tag.stderr)
    report1 = json.loads(r1.read_text(encoding="utf-8"))
    assert report1["gate_passed"] is True
    assert report1["metrics"]["total_cases"] == 1
    assert report1["options"]["dataset"] == "smoke"
    assert report1["options"]["tags"] == ["vpn"]
    assert report1["missing_case_ids"] == []
    assert report1["dataset_sha256"] != full_smoke_sha
    assert [c["case_id"] for c in report1["cases"]] == ["s1"]

    # 3. Subset filter sets the required target set; -k omission fails the gate via missing_case_ids
    r2 = tmp_path / "r2.json"
    proc_k = _run_gate_subprocess(
        tmp_path,
        "deselect",
        [
            "--eval-datasets-dir",
            str(datasets_dir),
            "--eval-dataset=smoke",
            "--eval-tag=smoke",
            "-k",
            "s1",
            "--min-pass-rate=1.0",
            "--eval-report",
            str(r2),
        ],
    )
    assert proc_k.returncode == 1, (proc_k.stdout, proc_k.stderr)
    report2 = json.loads(r2.read_text(encoding="utf-8"))
    assert report2["gate_passed"] is False
    assert report2["missing_case_ids"] == ["s2", "s3"]

    # 4. Unknown case ID fails configuration as UsageError (exit 4)
    proc_bad_id = _run_gate_subprocess(
        tmp_path,
        "bad-id",
        [
            "--eval-datasets-dir",
            str(datasets_dir),
            "--eval-dataset=smoke",
            "--eval-case-id=no_such_case",
            "--min-pass-rate=1.0",
        ],
    )
    assert proc_bad_id.returncode == pytest.ExitCode.USAGE_ERROR, (proc_bad_id.stdout, proc_bad_id.stderr)

    # 5. Precedence: --eval-datasets-dir beats HARNESS_DATASET and uses manifest default ("other")
    r5 = tmp_path / "r5.json"
    proc_prec = _run_gate_subprocess(
        tmp_path,
        "precedence",
        [
            "--eval-datasets-dir",
            str(datasets_dir),
            "--min-pass-rate=1.0",
            "--eval-report",
            str(r5),
        ],
        env_overrides={"HARNESS_DATASET": str(tmp_path / "nonexistent.jsonl")},
    )
    assert proc_prec.returncode == 0, (proc_prec.stdout, proc_prec.stderr)
    report5 = json.loads(r5.read_text(encoding="utf-8"))
    assert report5["options"]["dataset"] == "other"
    assert report5["dataset_sha256"] == full_other_sha
    assert [c["case_id"] for c in report5["cases"]] == ["o1"]

    # 6. File-path override: explicit file path wins over --eval-datasets-dir
    direct_file = tmp_path / "direct.jsonl"
    _write_jsonl(
        direct_file,
        [
            {
                "id": "d1",
                "title": "Direct VPN",
                "category": "knowledge-base",
                "persona": "normal",
                "tags": ["direct"],
                "turns": ["How do I reset my VPN?"],
                "expected": {
                    "answer_pattern": "Reset VPN",
                    "tools": [{"name": "search_kb", "arguments": {"topic": "vpn"}}],
                },
            }
        ],
    )
    r6 = tmp_path / "r6.json"
    proc_file = _run_gate_subprocess(
        tmp_path,
        "file-override",
        [
            "--eval-datasets-dir",
            str(datasets_dir),
            "--eval-dataset",
            str(direct_file),
            "--min-pass-rate=1.0",
            "--eval-report",
            str(r6),
        ],
    )
    assert proc_file.returncode == 0, (proc_file.stdout, proc_file.stderr)
    report6 = json.loads(r6.read_text(encoding="utf-8"))
    assert report6["options"]["dataset"] == "direct"
    assert [c["case_id"] for c in report6["cases"]] == ["d1"]


def test_gate_filter_combinations_and_error_cases(tmp_path):
    datasets_dir = tmp_path / "datasets"
    datasets_dir.mkdir()
    _write_jsonl(datasets_dir / "smoke.jsonl", _sample_smoke_rows())

    # Repeated and comma-separated filter options normalize cleanly and narrow the run
    r_combo = tmp_path / "combo.json"
    proc_combo = _run_gate_subprocess(
        tmp_path,
        "combo",
        [
            "--eval-dataset=smoke",
            "--eval-tag=vpn,ticket",
            "--eval-tag=vpn",
            "--eval-category=ticket-lookup",
            "--eval-persona=normal",
            "--eval-case-id=s2",
            "--min-pass-rate=1.0",
            "--eval-report",
            str(r_combo),
        ],
        env_overrides={"HARNESS_DATASETS_DIR": str(datasets_dir)},
    )
    assert proc_combo.returncode == 0, (proc_combo.stdout, proc_combo.stderr)
    combo_report = json.loads(r_combo.read_text(encoding="utf-8"))
    assert combo_report["gate_passed"] is True
    assert combo_report["metrics"]["total_cases"] == 1
    assert [c["case_id"] for c in combo_report["cases"]] == ["s2"]
    assert combo_report["options"]["dataset"] == "smoke"
    assert combo_report["options"]["tags"] == ["vpn", "ticket"]
    assert combo_report["options"]["categories"] == ["ticket-lookup"]
    assert combo_report["options"]["personas"] == ["normal"]
    assert combo_report["options"]["case_ids"] == ["s2"]

    # Direct file mode with non-identifier filename stem stores dataset=None and supports subset filters
    weird_file = tmp_path / "bad name!.jsonl"
    _write_jsonl(weird_file, _sample_smoke_rows())
    r_weird = tmp_path / "weird.json"
    proc_weird = _run_gate_subprocess(
        tmp_path,
        "weird-file",
        [
            "--eval-dataset",
            str(weird_file),
            "--eval-tag=safety",
            "--min-pass-rate=1.0",
            "--eval-report",
            str(r_weird),
        ],
        env_overrides={"HARNESS_DATASETS_DIR": str(tmp_path / "missing-dir")},
    )
    assert proc_weird.returncode == 0, (proc_weird.stdout, proc_weird.stderr)
    weird_report = json.loads(r_weird.read_text(encoding="utf-8"))
    assert weird_report["options"]["dataset"] is None
    assert weird_report["options"]["tags"] == ["safety"]
    assert [c["case_id"] for c in weird_report["cases"]] == ["s3"]

    # Configuration/filter errors convert to UsageError (exit 4) even without --min-pass-rate
    error_cases = [
        ("missing-id", ["--eval-datasets-dir", str(datasets_dir), "--eval-dataset=missing"]),
        ("bad-persona", ["--eval-datasets-dir", str(datasets_dir), "--eval-dataset=smoke", "--eval-persona=bogus"]),
        ("empty-match", ["--eval-datasets-dir", str(datasets_dir), "--eval-dataset=smoke", "--eval-tag=vpn", "--eval-persona=boundary"]),
        ("bad-dir", ["--eval-datasets-dir", str(tmp_path / "missing-dir")]),
        ("bad-case-early", ["--eval-datasets-dir", str(datasets_dir), "--eval-dataset=smoke", "--eval-case-id=no_such_case"]),
    ]
    for name, extra_args in error_cases:
        target = "tests/test_dataset.py" if name == "bad-case-early" else "tests/test_golden.py"
        proc = _run_gate_subprocess(
            tmp_path,
            name,
            extra_args,
            test_target=target,
        )
        assert proc.returncode == pytest.ExitCode.USAGE_ERROR, (name, proc.stdout, proc.stderr)
