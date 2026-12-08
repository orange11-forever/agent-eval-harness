"""Run scripted conversations concurrently and evaluate each completed attempt."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from functools import partial
from time import perf_counter
from typing import cast
from uuid import uuid4

from pydantic import JsonValue

from backend.app.demo_agent import DemoAgent
from backend.app.models.trace import (
    CaseResult,
    CaseStatus,
    EvalScore,
    GoldenCase,
    RunOptions,
    TrajectoryStep,
)

from .evaluators.base import Evaluator, build_evaluators
from .simulator import AgentSession, UserSimulator
from .tracer import AttemptTrace, public_value


class TransientAgentError(Exception):
    """An adapter may raise this for a retryable provider failure, e.g. a rate limit."""


class _InvalidScores(Exception):
    """A fixed public message for an invalid evaluator result."""


AgentFactory = Callable[[], AgentSession]
ResultCallback = Callable[[CaseResult], Awaitable[None]]


class Runner:
    def __init__(
        self,
        options: RunOptions,
        *,
        agent_factory: AgentFactory | None = None,
        evaluators: Sequence[Evaluator] | None = None,
    ):
        if agent_factory is None:
            if options.agent not in {"demo", "demo-regression"}:
                raise ValueError(
                    f"Agent '{options.agent}' requires an explicit agent_factory."
                )
            agent_factory = partial(
                DemoAgent, regression=options.agent == "demo-regression"
            )
        self.options = options
        self.agent_factory = agent_factory
        self.evaluators = tuple(
            build_evaluators(options.judge) if evaluators is None else evaluators
        )
        self._slots = asyncio.Semaphore(options.concurrency)

    async def run_cases(
        self,
        cases: list[GoldenCase],
        on_result: ResultCallback | None = None,
    ) -> list[CaseResult]:
        """Stream completed results to the callback and return them in input order."""
        queue = iter(enumerate(cases))
        results: list[CaseResult | None] = [None] * len(cases)
        threshold = self.options.timeout_breaker_threshold
        timeout_streak = 0

        async def worker() -> None:
            nonlocal timeout_streak
            for index, item in queue:
                async with self._slots:
                    if threshold and timeout_streak >= threshold:
                        result = CaseResult(
                            case_id=item.id,
                            title=item.title,
                            category=item.category,
                            status="timeout",
                            attempts=0,
                            duration_ms=0,
                            error=f"Skipped: the batch timeout circuit opened after {threshold} consecutive timeouts.",
                        )
                    else:
                        result = await self._execute(item)
                        # Workers that finish after the circuit opens cannot reset it.
                        if threshold and timeout_streak < threshold:
                            timeout_streak = (
                                timeout_streak + 1 if result.status == "timeout" else 0
                            )
                if on_result is not None:
                    await on_result(result)
                results[index] = result

        workers = [
            asyncio.create_task(worker())
            for _ in range(min(len(cases), self.options.concurrency))
        ]
        try:
            await asyncio.gather(*workers)
        except BaseException:
            # A persistence failure or parent cancellation must stop every sibling before returning.
            for task in workers:
                task.cancel()
            await asyncio.gather(*workers, return_exceptions=True)
            raise
        return cast(list[CaseResult], results)

    async def run_case(self, case: GoldenCase) -> CaseResult:
        async with self._slots:
            return await self._execute(case)

    async def _execute(self, case: GoldenCase) -> CaseResult:
        started = perf_counter()
        loop = asyncio.get_running_loop()
        owner = asyncio.current_task()
        assert owner is not None
        initial_cancellations = owner.cancelling()
        evaluation_id = str(uuid4())
        steps: list[TrajectoryStep] = []
        scores: list[EvalScore] = []
        for attempt in range(1, self.options.retries + 2):
            deadline = loop.time() + self.options.timeout_s
            trace = AttemptTrace(
                attempt, started, len(steps), evaluation_id, deadline=deadline
            )
            phase = "agent"
            retry = False
            error = None
            output = None
            try:
                async with asyncio.timeout_at(deadline) as timer:
                    with trace.capture():
                        simulator = UserSimulator(case.persona, case.turns)
                        output = await simulator.converse(self.agent_factory())
                    # A cooperative adapter may complete synchronously or consume its cancellation.
                    if (
                        not timer.expired()
                        and owner.cancelling() > initial_cancellations
                    ):
                        raise asyncio.CancelledError
                    if loop.time() >= deadline:
                        raise TimeoutError
                    phase = "evaluator"
                    await self._grade(case, output, trace.steps, scores)
                    if loop.time() >= deadline:
                        raise TimeoutError
                status: CaseStatus = (
                    "passed" if all(score.passed for score in scores) else "failed"
                )
            except Exception as exc:
                timed_out = isinstance(exc, TimeoutError) or loop.time() >= deadline
                if timed_out:
                    status = "timeout"
                    error = f"The {phase} timed out on attempt {attempt} (limit {self.options.timeout_s:g}s)."
                else:
                    status = "error"
                    # Provider exception bodies can contain credentials, prompts or internal diagnostics.
                    error = (
                        str(exc)
                        if isinstance(exc, _InvalidScores)
                        else f"The {phase} failed ({type(exc).__name__})."
                    )
                trace.append(
                    "error",
                    phase,
                    error,
                    turn=trace.last_turn if phase == "agent" else None,
                )
                retry = (
                    phase == "agent"
                    and attempt <= self.options.retries
                    and (
                        timed_out
                        or isinstance(exc, (ConnectionError, TransientAgentError))
                    )
                )
            if owner.cancelling() > initial_cancellations:
                # Even an adapter/evaluator that caught cancellation cannot turn it into a score or retry.
                raise asyncio.CancelledError
            steps.extend(trace.steps)
            if not retry:
                break

        return CaseResult(
            case_id=case.id,
            title=case.title,
            category=case.category,
            status=status,
            error=error,
            output=output,
            steps=steps,
            scores=scores,
            attempts=attempt,
            duration_ms=(perf_counter() - started) * 1000,
            input_tokens=sum(step.input_tokens for step in steps),
            output_tokens=sum(step.output_tokens for step in steps),
        )

    async def _grade(
        self,
        case: GoldenCase,
        output: JsonValue,
        steps: list[TrajectoryStep],
        scores: list[EvalScore],
    ) -> None:
        if not self.evaluators:
            raise _InvalidScores("No evaluators were configured.")
        names = set()
        for evaluator in self.evaluators:
            verdict = await evaluator.evaluate(case, output, list(steps))
            if not isinstance(verdict, list) or not verdict:
                raise _InvalidScores("An evaluator returned no valid scores.")
            for value in verdict:
                data = value.model_dump() if isinstance(value, EvalScore) else value
                score = EvalScore.model_validate(data, strict=True)
                if (
                    not score.name.strip()
                    or not score.reason.strip()
                    or score.name in names
                ):
                    raise _InvalidScores(
                        "Evaluator scores require distinct names and a reason."
                    )
                names.add(score.name)
                scores.append(
                    score.model_copy(update={"reason": public_value(score.reason)})
                )
