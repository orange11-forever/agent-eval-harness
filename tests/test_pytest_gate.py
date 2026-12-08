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


