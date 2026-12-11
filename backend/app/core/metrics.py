"""Aggregate the same case results for the API and pytest gate."""
import math
import os
from collections.abc import Sequence
from typing import Literal

from backend.app.models.trace import CaseResult, GoldenCase, RunMetrics


def token_prices() -> tuple[float, float] | None:
    values = [os.getenv(f"HARNESS_{kind}_USD_PER_MILLION") for kind in ("INPUT", "OUTPUT")]
    if all(value in {None, ""} for value in values):
        return None
    if not all(values):
        raise ValueError("configure both input and output token prices")
    prices = tuple(float(value) for value in values)
    if any(not math.isfinite(price) or price < 0 for price in prices):
        raise ValueError("token prices must be finite nonnegative numbers")
    return prices[0], prices[1]


def summarize(
    results: Sequence[CaseResult],
    min_pass_rate: float,
    *,
    cases: Sequence[GoldenCase] | None = None,
    judge: Literal["off", "llm"] = "off",
    prices: tuple[float, float] | None = None,
) -> RunMetrics:
    if not results:
        raise ValueError("an empty suite cannot be scored")
    by_id = {result.case_id: result for result in results}
    if len(by_id) != len(results):
        raise ValueError("duplicate case results")
    quality_case_ids = None
    if cases is not None:
        if len(cases) != len(results) or set(by_id) != {case.id for case in cases}:
            raise ValueError("run results do not cover the dataset")
        quality_case_ids = {
            case.id for case in cases if judge == "llm" or any(
                check.output_schema is not None or check.answer_pattern is not None
                for check in [case.expected, *case.expected.per_turn]
            )
        }
    dimensions: dict[str, list[bool]] = {"quality": [], "trajectory": []}
    for result in results:
        for dimension, flags in dimensions.items():
            scores = [s for s in result.scores if s.dimension == dimension]
            if result.status in {"timeout", "error"}:
                if dimension == "trajectory" or scores or quality_case_ids is None or result.case_id in quality_case_ids:
                    flags.append(False)
            elif scores:
                flags.append(all(s.passed for s in scores))
    tool_scores = {
        result.case_id: score.passed and result.status not in {"timeout", "error"}
        for result in results for score in result.scores if score.name == "tool_accuracy"
    }
    tool_ids = tool_scores.keys() if cases is None else [
        case.id for case in cases
        if case.expected.tools is not None or any(turn.tools is not None for turn in case.expected.per_turn)
    ]
    tools = [tool_scores.get(case_id, False) for case_id in tool_ids]
    count = len(results)
    passed = sum(result.status == "passed" for result in results)
    latencies = sorted(result.duration_ms for result in results if result.attempts > 0)
    latency_count = len(latencies)
    inputs = sum(result.input_tokens for result in results)
    outputs = sum(result.output_tokens for result in results)

    def rate(values: list[bool]) -> float | None:
        return sum(values) / len(values) if values else None

    return RunMetrics(
        total_cases=count, passed_cases=passed, pass_rate=passed / count,
        gate_passed=passed / count >= min_pass_rate,
        mean_latency_ms=sum(latencies) / latency_count if latency_count else None,
        p95_latency_ms=latencies[math.ceil(0.95 * latency_count) - 1] if latency_count else None,
        input_tokens=inputs, output_tokens=outputs,
        estimated_cost_usd=(inputs * prices[0] + outputs * prices[1]) / 1_000_000 if prices else None,
        tool_accuracy=rate(tools), trajectory_pass_rate=rate(dimensions["trajectory"]),
        quality_pass_rate=rate(dimensions["quality"]),
    )
