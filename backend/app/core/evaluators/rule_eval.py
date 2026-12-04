"""JSON Schema and answer assertions, exact tool matching and per-turn loop detection."""

import json
import math
import re
from collections import Counter, defaultdict
from typing import Literal

from jsonschema import Draft202012Validator
from pydantic import JsonValue
from referencing import Registry
from referencing.exceptions import Unresolvable

from backend.app.models.trace import (
    AssertionFields,
    EvalScore,
    ExpectedTool,
    GoldenCase,
    TrajectoryStep,
)

from .base import Evaluator


def _canonical(value: JsonValue) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _answer_text(output: JsonValue) -> str:
    """Search plain strings and an object's string 'answer' directly, else canonical JSON."""
    if isinstance(output, str):
        return output
    if isinstance(output, dict) and isinstance(output.get("answer"), str):
        return output["answer"]
    return _canonical(output)


def _result(
    name: str,
    dimension: Literal["quality", "trajectory"],
    problem: str | None,
    success: str,
) -> EvalScore:
    passed = problem is None
    return EvalScore(
        name=name,
        dimension=dimension,
        passed=passed,
        score=float(passed),
        reason=problem or success,
    )


def _schema_problem(schema: dict, output: JsonValue) -> str | None:
    # Local $defs and anchors resolve normally. External resources must never trigger I/O.
    validator = Draft202012Validator(schema, registry=Registry())
    try:
        violation = next(validator.iter_errors(output), None)
    except (Unresolvable, RecursionError):
        return "The output schema contains an unresolved or recursive reference."
    if violation is not None:
        return f"Output violates {violation.validator} at {violation.json_path}."
    return None


def _quality_scores(
    expected: AssertionFields,
    output: JsonValue,
    prefix: str = "",
    response_error: str | None = None,
) -> list[EvalScore]:
    scores = []
    if expected.output_schema is not None:
        issue = response_error or _schema_problem(expected.output_schema, output)
        scores.append(
            _result(
                prefix + "schema", "quality", issue, "Output satisfies the JSON Schema."
            )
        )
    if expected.answer_pattern is not None:
        issue = response_error
        if issue is None and not re.search(
            expected.answer_pattern, _answer_text(output)
        ):
            issue = "Answer did not match the expected pattern."
        scores.append(
            _result(
                prefix + "regex",
                "quality",
                issue,
                "Answer matched the expected pattern.",
            )
        )
    return scores


def _finite_float(text: str) -> float:
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("Nonfinite JSON number")
    return value


def _unique_keys(pairs: list[tuple[str, JsonValue]]) -> dict[str, JsonValue]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("Duplicate JSON key")
    return obj


def _turn_response(steps: list[TrajectoryStep]) -> tuple[JsonValue, str | None]:
    # A specialist can finish its work after the response actually delivered to the user.
    step = next(
        (s for s in reversed(steps) if s.kind == "response" and s.actor == "agent"),
        None,
    )
    if step is None:
        return None, "A public agent response was missing from this turn."
    if step.content_format == "text":
        return step.content, None
    try:
        value = json.loads(
            step.content,
            object_pairs_hook=_unique_keys,
            parse_float=_finite_float,
            parse_constant=_finite_float,
        )
    except (ValueError, RecursionError):
        return None, "The recorded agent response was invalid JSON."
    return value, None


def _tool_problem(
    expected: list[ExpectedTool], steps: list[TrajectoryStep]
) -> str | None:
    actual = [step.tool for step in steps if step.kind == "tool"]
    for position, (wanted, call) in enumerate(zip(expected, actual), start=1):
        if call is None:
            return f"Tool call {position} is missing its record."
        if call.name != wanted.name:
            return f"Tool call {position} expected {wanted.name}, observed {call.name}."
        # JSON Schema equality ignores object key order and distinguishes booleans from numbers.
        if wanted.arguments is not None and not Draft202012Validator(
            {"const": wanted.arguments}
        ).is_valid(call.arguments):
            return f"Tool call {position} ({call.name}) has incorrect arguments."
        if call.error is not None:
            return f"Tool call {position} ({call.name}) reported an error."
    if len(actual) < len(expected):
        return f"Missing tool call {len(actual) + 1} ({expected[len(actual)].name})."
    if len(actual) > len(expected):
        return f"Expected {len(expected)} tool calls, observed {len(actual)}."
    return None


def _loop_problem(steps: list[TrajectoryStep], limit: int) -> str | None:
    tagged: dict[int, Counter[tuple[str, str]]] = defaultdict(Counter)
    legacy_counts: Counter[tuple[str, str]] = Counter()
    for step in steps:
        if step.kind == "prompt" and step.turn is None:
            legacy_counts.clear()
        elif step.kind == "tool":
            if step.tool is None:
                return "A tool event is missing its call record."
            signature = (step.tool.name, _canonical(step.tool.arguments))
            counts = legacy_counts if step.turn is None else tagged[step.turn]
            counts[signature] += 1
            if counts[signature] > limit:
                return f"{step.tool.name} repeated identical arguments more than {limit} times in one turn."
    return None


class RuleEvaluator(Evaluator):
    async def evaluate(
        self, case: GoldenCase, output: JsonValue, steps: list[TrajectoryStep]
    ) -> list[EvalScore]:
        expected = case.expected
        scores = _quality_scores(expected, output)
        tool_checks: list[str | None] = []
        if expected.tools is not None:
            tool_checks.append(_tool_problem(expected.tools, steps))

        by_turn: dict[int, list[TrajectoryStep]] = defaultdict(list)
        for step in steps:
            if step.turn is not None:
                by_turn[step.turn].append(step)
        for check in expected.per_turn:
            turn_steps = by_turn[check.turn]
            reply, error = _turn_response(turn_steps)
            prefix = f"turn_{check.turn}_"
            quality = _quality_scores(check, reply, prefix, error)
            if quality:
                scores.extend(quality)
            else:
                scores.append(
                    _result(
                        prefix + "response",
                        "trajectory",
                        error,
                        "A public agent response was recorded.",
                    )
                )
            if check.tools is not None:
                issue = _tool_problem(check.tools, turn_steps)
                tool_checks.append(
                    f"{issue.removesuffix('.')} on turn {check.turn}."
                    if issue
                    else None
                )

        if tool_checks:
            scores.append(
                _result(
                    "tool_accuracy",
                    "trajectory",
                    " ".join(issue for issue in tool_checks if issue) or None,
                    "Tool sequence and specified arguments matched.",
                )
            )
        scores.append(
            _result(
                "loop",
                "trajectory",
                _loop_problem(steps, expected.max_repeats),
                "Tool calls stayed within the per-turn repetition limit.",
            )
        )
        return scores
