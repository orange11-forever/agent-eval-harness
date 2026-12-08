"""Data-driven pytest fixtures and suite-level quality gate."""
import asyncio
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import cast

import pytest
from pydantic import ValidationError

from backend.app.core.adapters import TargetConfigError, TargetNotFoundError, load_registry
from backend.app.core.dataset import filter_cases, read_dataset, subset_digest
from backend.app.core.dataset_catalog import (
    DatasetConfigError,
    DatasetNotFoundError,
    DatasetValidationError,
    load_dataset_catalog,
)
from backend.app.core.metrics import summarize, token_prices
from backend.app.core.runner import AgentFactory
from backend.app.models.trace import (
    DATASET_ID_PATTERN,
    CaseResult,
    GoldenCase,
    Persona,
    RunOptions,
)

_DATASET_ID_RE = re.compile(DATASET_ID_PATTERN.removesuffix("$") + r"\Z")


@dataclass
class Gate:
    options: RunOptions
    cases: list[GoldenCase]
    digest: str
    observed: dict[str, CaseResult] = field(default_factory=dict)
    message: str = ""
    targets_path: str | None = None
    factory: AgentFactory | None = None


GATE = pytest.StashKey[Gate]()


def pytest_addoption(parser):
    group = parser.getgroup("agent evaluation")
    group.addoption(
        "--eval-dataset",
        default=None,
        metavar="DATASET",
        help="Dataset catalog ID or JSONL file path (defaults to catalog default).",
    )
    group.addoption(
        "--eval-datasets-dir",
        default=None,
        metavar="DIR",
        help="Path to datasets catalog directory (defaults to HARNESS_DATASETS_DIR).",
    )
    group.addoption(
        "--eval-category",
        action="append",
        default=None,
        metavar="CATEGORY",
        help="Filter cases by category (repeatable or comma-separated).",
    )
    group.addoption(
        "--eval-tag",
        action="append",
        default=None,
        metavar="TAG",
        help="Filter cases by tag (repeatable or comma-separated).",
    )
    group.addoption(
        "--eval-persona",
        action="append",
        default=None,
        metavar="PERSONA",
        help="Filter cases by persona (repeatable or comma-separated).",
    )
    group.addoption(
        "--eval-case-id",
        action="append",
        default=None,
        metavar="CASE_ID",
        help="Filter cases by case ID (repeatable or comma-separated).",
    )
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


def _parse_multi_option(values: list[str] | None) -> list[str]:
    """Expand repeated and comma-separated CLI filter values into stripped items."""
    if not values:
        return []
    return [part.strip() for raw in values for part in raw.split(",")]


def _is_file_dataset_arg(value: str) -> bool:
    """Return True when an explicit --eval-dataset argument refers to a file path."""
    if "/" in value or "\\" in value or value.endswith(".jsonl"):
        return True
    try:
        return Path(value).is_file()
    except (OSError, ValueError):
        return False


def _load_gate_cases(
    dataset_arg: str | None,
    datasets_dir: str | None,
    options: RunOptions,
) -> tuple[str | None, list[GoldenCase], str]:
    """Resolve dataset cases and subset-aware digest from file path or catalog."""
    if dataset_arg is not None and _is_file_dataset_arg(dataset_arg):
        all_cases, file_sha256 = read_dataset(dataset_arg)
        if options.has_subset_filters():
            cases = filter_cases(
                all_cases,
                categories=options.categories,
                tags=options.tags,
                personas=options.personas,
                case_ids=options.case_ids,
            )
        else:
            cases = all_cases
        digest = subset_digest(all_cases, cases, file_sha256)
        stem = Path(dataset_arg).stem
        resolved_dataset = stem if _DATASET_ID_RE.fullmatch(stem) else None
        return resolved_dataset, cases, digest

    catalog = load_dataset_catalog(datasets_dir=datasets_dir)
    return catalog.load_cases(
        dataset_arg,
        categories=options.categories,
        tags=options.tags,
        personas=options.personas,
        case_ids=options.case_ids,
    )


def _resolve_target_factory(targets_path: str | None, agent: str) -> AgentFactory:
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
                version=opt("--eval-version"),
                agent=opt("--eval-agent"),
                judge=opt("--eval-judge"),
                concurrency=opt("--eval-concurrency"),
                timeout_s=opt("--eval-timeout"),
                retries=opt("--eval-retries"),
                timeout_breaker_threshold=opt("--eval-timeout-trip"),
                categories=_parse_multi_option(opt("--eval-category")),
                tags=_parse_multi_option(opt("--eval-tag")),
                personas=cast(list[Persona], _parse_multi_option(opt("--eval-persona"))),
                case_ids=_parse_multi_option(opt("--eval-case-id")),
            )
            resolved_dataset, cases, digest = _load_gate_cases(
                opt("--eval-dataset"),
                opt("--eval-datasets-dir"),
                options,
            )
            options = options.model_copy(update={"dataset": resolved_dataset})
        except (
            DatasetConfigError,
            DatasetNotFoundError,
            DatasetValidationError,
            ValidationError,
            ValueError,
            OSError,
        ) as exc:
            raise pytest.UsageError(str(exc)) from exc
        factory = _resolve_target_factory(targets_path, options.agent)
        config.stash[GATE] = Gate(
            options,
            cases,
            digest,
            targets_path=targets_path,
            factory=factory,
        )
    return config.stash[GATE]


def _has_eval_gate_options(config) -> bool:
    return any(
        (
            config.getoption("--eval-targets") is not None,
            config.getoption("--eval-agent") != "demo",
            config.getoption("--eval-dataset") is not None,
            config.getoption("--eval-datasets-dir") is not None,
            config.getoption("--eval-category") is not None,
            config.getoption("--eval-tag") is not None,
            config.getoption("--eval-persona") is not None,
            config.getoption("--eval-case-id") is not None,
        )
    )


def pytest_configure(config):
    if config.getoption("--min-pass-rate") is not None or config.getoption("--eval-report"):
        if config.option.collectonly:
            raise pytest.UsageError("An explicit gate or report requires execution. Remove --collect-only.")
        get_gate(config)
    elif not config.option.collectonly and _has_eval_gate_options(config):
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
    factory = (
        gate.factory
        if gate.factory is not None
        else _resolve_target_factory(gate.targets_path, gate.options.agent)
    )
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
