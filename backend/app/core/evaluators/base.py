"""Extension point for asynchronous evaluation of a single case."""

from abc import ABC, abstractmethod
from typing import Literal

from pydantic import JsonValue

from backend.app.models.trace import EvalScore, GoldenCase, TrajectoryStep


class Evaluator(ABC):
    @abstractmethod
    async def evaluate(
        self, case: GoldenCase, output: JsonValue, steps: list[TrajectoryStep]
    ) -> list[EvalScore]:
        """Grade the final output and the public trajectory for its attempt."""


def build_evaluators(judge: Literal["off", "llm"] = "off") -> list[Evaluator]:
    from .rule_eval import RuleEvaluator

    evaluators: list[Evaluator] = [RuleEvaluator()]
    if judge == "llm":
        from .llm_judge import LLMJudge

        evaluators.append(LLMJudge())
    elif judge != "off":
        raise ValueError(f"Unknown judge mode: {judge!r}")
    return evaluators
