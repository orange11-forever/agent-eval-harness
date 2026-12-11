import pytest

from backend.app.core.metrics import summarize
from backend.app.models.trace import CaseResult, EvalScore, GoldenCase


def result(index, status="passed"):
    return CaseResult(
        case_id=str(index), title="sample", category="sample", status=status,
        duration_ms=index, input_tokens=100, output_tokens=50,
        scores=[EvalScore(name="regex", dimension="quality", score=1, passed=True, reason="matched")]
        if status == "passed" else [],
    )


def test_nearest_rank_and_gate_denominator():
    rows = [result(i) for i in range(1, 20)] + [result(20, "timeout")]
    metrics = summarize(rows, 0.95, prices=(1, 2))
    assert metrics.p95_latency_ms == 19
    assert metrics.mean_latency_ms == 10.5
    assert metrics.gate_passed and metrics.pass_rate == 0.95
    assert metrics.quality_pass_rate == 0.95
    assert metrics.estimated_cost_usd == pytest.approx(0.004)
    assert metrics.tool_accuracy is None
    assert not summarize(rows, 1).gate_passed


def test_empty_suite_cannot_pass():
    with pytest.raises(ValueError, match="empty"):
        summarize([], 0)


def test_circuit_skips_are_excluded_from_latency_only():
    measured = [result(0), result(20, "timeout"), result(100)]
    skipped = [
        result(i, "timeout").model_copy(update={"attempts": 0, "duration_ms": 0})
        for i in range(101, 141)
    ]
    metrics = summarize(measured + skipped, 0.85)
    assert metrics.mean_latency_ms == 40
    assert metrics.p95_latency_ms == 100
    assert metrics.total_cases == 43
    assert metrics.passed_cases == 2
    assert metrics.pass_rate == pytest.approx(2 / 43)
    assert not metrics.gate_passed


def test_latency_is_absent_when_no_case_was_attempted():
    skipped = result(0, "timeout").model_copy(update={"attempts": 0})
    metrics = summarize([skipped], 0.85)
    assert metrics.mean_latency_ms is None
    assert metrics.p95_latency_ms is None


def test_error_denominators_follow_case_assertions_and_judge_mode():
    case = GoldenCase(id="1", title="No tools", category="policy", turns=["Hello"], expected={"tools": []})
    rows = [result(1, "timeout")]
    metrics = summarize(rows, 1, cases=[case])
    assert metrics.quality_pass_rate is None
    assert metrics.tool_accuracy == metrics.trajectory_pass_rate == 0
    assert summarize(rows, 1, cases=[case], judge="llm").quality_pass_rate == 0
