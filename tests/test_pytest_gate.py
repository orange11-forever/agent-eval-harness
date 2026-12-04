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
