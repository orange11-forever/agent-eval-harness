"""Data-driven pytest fixtures and suite-level quality gate."""
import asyncio
import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile

import pytest

from backend.app.core.adapters import TargetConfigError, TargetNotFoundError, load_registry
from backend.app.core.dataset import DEFAULT_DATASET, read_dataset
from backend.app.core.metrics import summarize, token_prices
from backend.app.models.trace import CaseResult, GoldenCase, RunOptions


@dataclass
class Gate:
    options: RunOptions
    cases: list[GoldenCase]
    digest: str
    observed: dict[str, CaseResult] = field(default_factory=dict)
    message: str = ""
    targets_path: str | None = None


GATE = pytest.StashKey[Gate]()


def pytest_addoption(parser):
    group = parser.getgroup("agent evaluation")
    group.addoption("--eval-dataset", default=str(DEFAULT_DATASET), metavar="JSONL")
    group.addoption("--min-pass-rate", type=float, default=None, help="Require the full dataset and this pass rate (0..1).")
    group.addoption("--eval-agent", default="demo")
    group.addoption("--eval-targets", default=None, metavar="JSON", help="Path to targets.json (defaults to HARNESS_TARGETS_FILE).")
    group.addoption("--eval-version", default="demo-v1")
    group.addoption("--eval-judge", choices=["off", "llm"], default="off")
    group.addoption("--eval-concurrency", type=int, default=4)
    group.addoption("--eval-timeout", type=float, default=30.0, metavar="SECONDS")
    group.addoption("--eval-timeout-trip", type=int, default=3, metavar="COUNT",
                    help="Open the batch circuit after consecutive exhausted timeouts; 0 disables it.")
    group.addoption("--eval-retries", type=int, default=1)
    group.addoption("--eval-report", metavar="PATH", help="Write the complete gate report and traces as JSON.")


def _resolve_target_factory(targets_path: str | None, agent: str):
    try:
        return load_registry(targets_path).resolve_factory(agent)
    except (TargetConfigError, TargetNotFoundError, ValueError) as exc:
        raise pytest.UsageError(str(exc)) from exc


def get_gate(config) -> Gate:
    if GATE not in config.stash:
        opt = config.getoption
        minimum = opt("--min-pass-rate")
        targets_path = opt("--eval-targets")
        try:
            options = RunOptions(
                min_pass_rate=minimum if minimum is not None else 0.85,
                version=opt("--eval-version"), agent=opt("--eval-agent"), judge=opt("--eval-judge"),
                concurrency=opt("--eval-concurrency"), timeout_s=opt("--eval-timeout"), retries=opt("--eval-retries"),
                timeout_breaker_threshold=opt("--eval-timeout-trip"),
            )
            cases, digest = read_dataset(opt("--eval-dataset"))
        except (ValueError, OSError) as exc:
            raise pytest.UsageError(str(exc)) from exc
        _resolve_target_factory(targets_path, options.agent)
        config.stash[GATE] = Gate(options, cases, digest, targets_path=targets_path)
    return config.stash[GATE]


def pytest_configure(config):
    if config.getoption("--min-pass-rate") is not None or config.getoption("--eval-report"):
        if config.option.collectonly:
            raise pytest.UsageError("An explicit gate or report requires execution. Remove --collect-only.")
        get_gate(config)
    elif not config.option.collectonly and (
        config.getoption("--eval-targets") is not None or config.getoption("--eval-agent") != "demo"
    ):
        get_gate(config)


def pytest_generate_tests(metafunc):
    if "harness_case" in metafunc.fixturenames:
        gate = get_gate(metafunc.config)
        metafunc.parametrize("harness_case", gate.cases, ids=[case.id for case in gate.cases])


@pytest.fixture(scope="session")
def _harness_batch(request):
    from backend.app.core.runner import Runner

    gate = get_gate(request.config)
    selected = set()
    for item in request.session.items:
        callspec = getattr(item, "callspec", None)
        case = callspec.params.get("harness_case") if callspec else None
        if isinstance(case, GoldenCase):
            selected.add(case.id)
    cases = [case for case in gate.cases if case.id in selected]
    factory = _resolve_target_factory(gate.targets_path, gate.options.agent)
    results = asyncio.run(Runner(gate.options, agent_factory=factory).run_cases(cases))
    return {result.case_id: result for result in results}


@pytest.fixture
def harness_result(request, harness_case, _harness_batch):
    result = _harness_batch[harness_case.id]
    get_gate(request.config).observed[harness_case.id] = result
    return result


def write_report(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        try:
            json.dump(data, file, ensure_ascii=False, indent=2, allow_nan=False)
            file.write("\n")
        except BaseException:
            file.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


@pytest.hookimpl(trylast=True)
def pytest_sessionfinish(session, exitstatus):
    config = session.config
    required = config.getoption("--min-pass-rate") is not None or bool(config.getoption("--eval-report"))
    if config.option.collectonly or exitstatus in {pytest.ExitCode.USAGE_ERROR, pytest.ExitCode.INTERRUPTED, pytest.ExitCode.INTERNAL_ERROR}:
        return
    if GATE not in config.stash and not required:
        return
    gate = get_gate(config)
    if not gate.observed and not required:
        return
    selected = [case for case in gate.cases if case.id in gate.observed]
    rows = [gate.observed[case.id] for case in selected]
    missing = [case.id for case in gate.cases if case.id not in gate.observed]
    metrics = summarize(rows, gate.options.min_pass_rate, cases=selected,
                        judge=gate.options.judge, prices=token_prices()) if rows else None
    passed = bool(metrics and metrics.gate_passed and (not required or not missing))
    if not passed and exitstatus in {pytest.ExitCode.OK, pytest.ExitCode.NO_TESTS_COLLECTED}:
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
    count = metrics.passed_cases if metrics else 0
    state = "PASS" if passed else "FAIL"
    gate.message = f"Agent gate {state} | {count}/{len(rows)} passed | threshold {gate.options.min_pass_rate:.2%}"
    if required and missing:
        gate.message += f" | {len(missing)} required case(s) missing"
    output = config.getoption("--eval-report")
    if output:
        metric_data = metrics.model_dump() if metrics else None
        if metric_data:
            metric_data["gate_passed"] = passed
        write_report(Path(output), {
            "gate_passed": passed, "dataset_sha256": gate.digest, "options": gate.options.model_dump(),
            "metrics": metric_data, "missing_case_ids": missing, "cases": [r.model_dump(mode="json") for r in rows],
        })


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if GATE in config.stash and config.stash[GATE].message:
        terminalreporter.write_sep("=", config.stash[GATE].message)
