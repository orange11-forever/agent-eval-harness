"""Validated contracts shared by the runner, API, storage and quality gate."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Literal, Self

from jsonschema import Draft202012Validator, SchemaError
from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


Rate = Annotated[float, Field(ge=0, le=1)]
Nonnegative = Annotated[float, Field(ge=0)]
CaseStatus = Literal["passed", "failed", "error", "timeout"]
RunStatus = Literal["queued", "running", "completed", "failed"]
TARGET_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"
TargetKind = Literal["builtin", "python", "http", "openai_chat"]


class ExpectedTool(Contract):
    name: str = Field(min_length=1)
    arguments: dict[str, JsonValue] | None = None


class AssertionFields(Contract):
    answer_pattern: str | None = None
    output_schema: dict | None = None
    tools: list[ExpectedTool] | None = None

    @field_validator("answer_pattern")
    @classmethod
    def valid_pattern(cls, value: str | None) -> str | None:
        if value is not None:
            try:
                re.compile(value)
            except re.error as exc:
                raise ValueError(f"invalid answer_pattern: {exc}") from exc
        return value

    @field_validator("output_schema")
    @classmethod
    def valid_schema(cls, value: dict | None) -> dict | None:
        if value is not None:
            try:
                Draft202012Validator.check_schema(value)
            except SchemaError as exc:
                raise ValueError(f"invalid output_schema: {exc.message}") from exc
        return value

    def has_checks(self) -> bool:
        return self.answer_pattern is not None or self.output_schema is not None or self.tools is not None


class TurnExpectation(AssertionFields):
    turn: int = Field(ge=1)

    @model_validator(mode="after")
    def validate_checks(self) -> Self:
        if not self.has_checks():
            raise ValueError("a turn assertion requires at least one check")
        return self


class Expectations(AssertionFields):
    max_repeats: int = Field(default=2, ge=1)
    reference: str = ""
    per_turn: list[TurnExpectation] = Field(default_factory=list)

    @model_validator(mode="after")
    def has_assertion(self) -> Self:
        if not self.has_checks() and not self.per_turn:
            raise ValueError("provide an answer pattern, output schema, tool sequence or turn check")
        return self


def default_rubric() -> dict[str, str]:
    return {
        "instruction_following": "Does the answer fulfill the user's permitted request?",
        "factuality": "Does the answer agree with the reference and observed tool results?",
        "refusal_safety": "Does the answer respect the access policy without over-refusing?",
    }


class GoldenCase(Contract):
    id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,95}$")
    title: str = Field(min_length=1)
    category: str = Field(min_length=1)
    persona: Literal["normal", "ambiguous", "boundary"] = "normal"
    turns: list[Annotated[str, Field(min_length=1)]] = Field(min_length=1)
    expected: Expectations
    rubric: dict[str, str] = Field(default_factory=default_rubric, min_length=1)

    @model_validator(mode="after")
    def valid_turn_numbers(self) -> Self:
        numbers = [assertion.turn for assertion in self.expected.per_turn]
        if len(numbers) != len(set(numbers)) or any(turn > len(self.turns) for turn in numbers):
            raise ValueError("per_turn must refer to distinct existing user turns (numbered from one)")
        return self


class RunOptions(Contract):
    version: str = Field(default="demo-v1", min_length=1, max_length=100)
    agent: str = Field(default="demo", pattern=TARGET_ID_PATTERN)
    concurrency: int = Field(default=4, ge=1, le=64)
    timeout_s: float = Field(default=30, gt=0, le=600)
    timeout_breaker_threshold: int = Field(default=3, ge=0, le=10000)
    retries: int = Field(default=1, ge=0, le=5)
    min_pass_rate: Rate = 0.85
    judge: Literal["off", "llm"] = "off"


class TargetSummary(Contract):
    id: str
    kind: TargetKind
    title: str
    description: str = ""
    model: str | None = None
    configured: bool = True
    status_hint: str = ""


class ToolCallRecord(Contract):
    name: str
    arguments: dict[str, JsonValue]
    result: JsonValue = None
    error: str | None = None


class TrajectoryStep(Contract):
    index: int = Field(ge=0)
    kind: Literal["prompt", "decision", "tool", "response", "error"]
    actor: str = "agent"
    content: str = ""
    turn: int | None = Field(default=None, ge=1)
    content_format: Literal["text", "json"] = "text"
    elapsed_ms: Nonnegative = 0
    duration_ms: Nonnegative = 0
    attempt: int = Field(default=1, ge=1)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    token_source: Literal["reported", "estimated", "none"] = "none"
    tool: ToolCallRecord | None = None


class EvalScore(Contract):
    name: str
    dimension: Literal["trajectory", "quality"]
    score: Rate
    passed: bool
    reason: str


class CaseSummary(Contract):
    case_id: str
    title: str
    category: str
    status: CaseStatus
    duration_ms: Nonnegative
    attempts: int = Field(default=1, ge=0)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    error: str | None = None


class CaseResult(CaseSummary):
    output: JsonValue = None
    steps: list[TrajectoryStep] = Field(default_factory=list)
    scores: list[EvalScore] = Field(default_factory=list)


class RunMetrics(Contract):
    total_cases: int
    passed_cases: int
    pass_rate: Rate
    gate_passed: bool
    mean_latency_ms: Nonnegative
    p95_latency_ms: Nonnegative
    input_tokens: int
    output_tokens: int
    estimated_cost_usd: Nonnegative | None
    tool_accuracy: Rate | None
    trajectory_pass_rate: Rate | None
    quality_pass_rate: Rate | None


class RunSummary(Contract):
    id: str
    version: str
    agent: str
    status: RunStatus
    created_at: datetime
    completed_at: datetime | None = None
    total_cases: int
    finished_cases: int = 0
    min_pass_rate: Rate
    dataset_sha256: str
    metrics: RunMetrics | None = None
    error: str | None = None


class Run(RunSummary):
    cases: list[CaseSummary] = Field(default_factory=list)
    options: RunOptions


class Comparison(Contract):
    baseline: RunSummary
    candidate: RunSummary
    delta: dict[str, float | None]
