import asyncio
import json
from functools import partial, wraps
from threading import Barrier
from time import perf_counter

import pytest

from backend.app.core.evaluators.rule_eval import RuleEvaluator
from backend.app.core.runner import Runner
from backend.app.core.tracer import (
    current_evaluation_id,
    public_value,
    record_decision,
    record_tool,
    record_usage,
    trace_tool,
)
from backend.app.models.trace import GoldenCase, RunOptions, TrajectoryStep


def case(case_id, *messages, tools=None):
    return GoldenCase(
        id=case_id,
        title="Adapter case",
        category="adapter",
        turns=list(messages),
        expected={"answer_pattern": ".+", "tools": tools},
    )


def test_workers_overlap_within_limit_and_keep_input_order_and_private_traces():
    async def scenario():
        third_started = asyncio.Event()
        active = peak = 0
        completed = []

        @trace_tool(actor="worker")
        async def echo(message):
            await asyncio.sleep(0)
            return message

        class Session:
            async def respond(self, message):
                nonlocal active, peak
                active += 1
                peak = max(active, peak)
                try:
                    if message == "first":
                        await third_started.wait()
                    elif message == "third":
                        third_started.set()
                    return await echo(message)
                finally:
                    active -= 1

        async def on_result(result):
            completed.append(result.case_id)

        runner = Runner(RunOptions(concurrency=2), agent_factory=Session)
        cases = [case(name, name) for name in ("first", "second", "third")]
        results = await asyncio.wait_for(
            runner.run_cases(cases, on_result=on_result), 2
        )
        assert peak == 2 and active == 0
        assert completed[0] == "second"
        assert [result.case_id for result in results] == ["first", "second", "third"]
        for result in results:
            assert result.output == result.case_id and result.status == "passed"
            (call,) = [step for step in result.steps if step.kind == "tool"]
            assert call.actor == "worker"
            assert call.tool.arguments == {"message": result.case_id}
            assert call.tool.result == result.case_id

    asyncio.run(scenario())


def test_retry_preserves_all_usage_and_errors_but_grades_only_fresh_session():
    sessions = []

    @trace_tool
    def lookup(message, fail):
        if fail:
            raise ConnectionError("upstream diagnostic containing a credential")
        return message

    class Session:
        def __init__(self):
            sessions.append(self)
            self.first_attempt = len(sessions) == 1
            self.seen = []

        async def respond(self, message):
            self.seen.append(message)
            record_decision("Look up the requested record.", actor="router")
            record_usage(input_tokens=7, output_tokens=3)
            if message == "finish":
                return lookup(message, self.first_attempt)
            return message

    item = case(
        "recover",
        "start",
        "finish",
        tools=[
            {
                "name": "lookup",
                "arguments": {"message": "finish", "fail": False},
            }
        ],
    )
    result = asyncio.run(
        Runner(RunOptions(retries=1), agent_factory=Session).run_case(item)
    )
    assert result.status == "passed" and result.attempts == 2
    assert [session.seen for session in sessions] == [
        ["start", "finish"],
        ["start", "finish"],
    ]
    assert result.input_tokens == 28 and result.output_tokens == 12
    assert {s.token_source for s in result.steps if s.input_tokens} == {"reported"}
    assert [s.index for s in result.steps] == list(range(len(result.steps)))
    assert all(
        a.elapsed_ms <= b.elapsed_ms for a, b in zip(result.steps, result.steps[1:])
    )
    assert any(s.kind == "error" and s.attempt == 1 for s in result.steps)
    failed, recovered = [s for s in result.steps if s.tool]
    assert failed.tool.error and recovered.tool.result == "finish"
    assert "upstream diagnostic" not in result.model_dump_json()


def test_timeouts_cancel_every_attempt_and_never_pass():
    async def scenario():
        ended = []

        class Blocked:
            async def respond(self, message):
                try:
                    record_usage(input_tokens=9, output_tokens=0)
                    await asyncio.Event().wait()
                finally:
                    ended.append(self)

        runner = Runner(RunOptions(retries=1, timeout_s=0.02), agent_factory=Blocked)
        result = await asyncio.wait_for(runner.run_case(case("timeout", "wait")), 2)
        assert result.status == "timeout" and result.attempts == len(ended) == 2
        assert ended[0] is not ended[1]
        assert result.input_tokens == 18 and result.scores == []
        assert [s.attempt for s in result.steps if s.kind == "error"] == [1, 2]

    asyncio.run(scenario())


def test_timeout_breaker_skips_unstarted_cases_preserves_order_and_resets_next_batch():
    async def scenario():
        started = []
        stored = []

        class Adapter:
            async def respond(self, message):
                started.append(message)
                if message != "ok":
                    await asyncio.Event().wait()
                return message

        async def save(result):
            stored.append((result.case_id, result.attempts))

        runner = Runner(
            RunOptions(
                concurrency=1, retries=0, timeout_s=0.015, timeout_breaker_threshold=2
            ),
            agent_factory=Adapter,
        )
        # The first success breaks the initial timeout streak. The next two timeouts trip the circuit.
        cases = [
            case(str(i), msg)
            for i, msg in enumerate(["t1", "ok", "t2", "t3", "ok", "t4"])
        ]
        results = await asyncio.wait_for(runner.run_cases(cases, save), 2)
        assert started == ["t1", "ok", "t2", "t3"]
        assert [r.case_id for r in results] == [str(i) for i in range(6)]
        assert [r.status for r in results] == [
            "timeout",
            "passed",
            "timeout",
            "timeout",
            "timeout",
            "timeout",
        ]
        assert stored == [(str(i), count) for i, count in enumerate([1, 1, 1, 1, 0, 0])]
        assert all(r.duration_ms == 0 and "circuit" in r.error for r in results[4:])
        (fresh,) = await runner.run_cases([case("next", "ok")])
        assert fresh.status == "passed" and fresh.attempts == 1 and started[-1] == "ok"

    asyncio.run(scenario())


def test_disabled_timeout_breaker_runs_the_entire_batch():
    class Adapter:
        async def respond(self, _message):
            raise TimeoutError

    options = RunOptions(concurrency=1, retries=1, timeout_breaker_threshold=0)
    results = asyncio.run(
        Runner(options, agent_factory=Adapter).run_cases(
            [case(str(i), "wait") for i in range(4)]
        )
    )
    assert [(r.status, r.attempts) for r in results] == [("timeout", 2)] * 4


def test_inflight_success_cannot_reopen_a_tripped_batch():
    async def scenario():
        in_progress = asyncio.Event()
        timed_out = asyncio.Event()
        finished = asyncio.Event()

        class Adapter:
            async def respond(self, message):
                if message == "first":
                    await in_progress.wait()
                    raise TimeoutError
                in_progress.set()
                await timed_out.wait()
                return message

        async def save(result):
            if result.case_id == "first":
                timed_out.set()
                await finished.wait()
            elif result.case_id == "second":
                finished.set()

        runner = Runner(
            RunOptions(concurrency=2, retries=0, timeout_breaker_threshold=1),
            agent_factory=Adapter,
        )
        items = [case(item, item) for item in ("first", "second", "third")]
        results = await asyncio.wait_for(runner.run_cases(items, save), 2)
        assert [(r.status, r.attempts) for r in results] == [
            ("timeout", 1),
            ("passed", 1),
            ("timeout", 0),
        ]

    asyncio.run(scenario())


def test_superseded_timeout_cannot_be_downgraded_to_an_adapter_error():
    class Adapter:
        async def respond(self, message):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                raise ValueError("provider translated cancellation") from None

    runner = Runner(RunOptions(timeout_s=0.02, retries=1), agent_factory=Adapter)
    result = asyncio.run(runner.run_case(case("deadline", "wait")))
    assert result.status == "timeout" and result.attempts == 2


def test_cancel_batch_cleans_up_workers_and_propagates_parent_cancellation():
    async def scenario():
        ready = asyncio.Event()
        opened, closed = [], []

        class Blocked:
            async def respond(self, message):
                opened.append(message)
                try:
                    if len(opened) == 2:
                        ready.set()
                    await asyncio.Event().wait()
                finally:
                    closed.append(message)

        runner = Runner(RunOptions(concurrency=2), agent_factory=Blocked)
        batch = asyncio.create_task(
            runner.run_cases([case(str(i), str(i)) for i in range(3)])
        )
        await asyncio.wait_for(ready.wait(), 2)
        batch.cancel()
        with pytest.raises(asyncio.CancelledError):
            await batch
        assert sorted(opened) == sorted(closed) == ["0", "1"]

    asyncio.run(scenario())


def test_direct_cancellation_still_propagates_when_an_adapter_consumes_it():
    async def scenario():
        started = asyncio.Event()
        graded = []

        class Adapter:
            async def respond(self, _message):
                started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    return "partial answer"

        class Observe:
            async def evaluate(self, *_):
                graded.append(True)
                return []

        runner = Runner(RunOptions(), agent_factory=Adapter, evaluators=[Observe()])
        task = asyncio.create_task(runner.run_case(case("cancel", "begin")))
        await asyncio.wait_for(started.wait(), 2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert not graded

    asyncio.run(scenario())


def test_permanent_agent_error_isolated_and_never_retried():
    class Session:
        async def respond(self, message):
            if message == "bad":
                raise ValueError("sensitive diagnostic")
            return message

    runner = Runner(RunOptions(retries=3), agent_factory=Session)
    error, good = asyncio.run(
        runner.run_cases([case("bad", "bad"), case("good", "good")])
    )
    assert error.status == "error" and error.attempts == 1 and not error.scores
    assert "ValueError" in error.error and "sensitive diagnostic" not in error.error
    assert good.status == "passed"


@pytest.mark.parametrize("verdict", [[], None, [{"passed": "true"}], ConnectionError()])
def test_broken_evaluator_fails_closed_even_after_another_evaluator_passes(verdict):
    class Adapter:
        async def respond(self, message):
            return message

    class Broken:
        async def evaluate(self, case, output, steps):
            if isinstance(verdict, Exception):
                raise verdict
            return verdict

    check = Runner(
        RunOptions(retries=2),
        agent_factory=Adapter,
        evaluators=[RuleEvaluator(), Broken()],
    )
    result = asyncio.run(check.run_case(case("grade", "hello")))
    assert result.status == "error" and result.attempts == 1
    assert result.output == "hello" and result.error


def test_persistence_error_aborts_batch_and_releases_other_worker():
    async def scenario():
        entered = asyncio.Event()
        cleaned_up = asyncio.Event()

        class Adapter:
            async def respond(self, message):
                if message == "slow":
                    entered.set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        cleaned_up.set()
                await entered.wait()
                return message

        async def save(result):
            raise OSError("storage unavailable")

        runner = Runner(RunOptions(concurrency=2), agent_factory=Adapter)
        with pytest.raises(OSError, match="storage unavailable"):
            await asyncio.wait_for(
                runner.run_cases([case("ok", "ok"), case("slow", "slow")], save), 2
            )
        assert cleaned_up.is_set()

    asyncio.run(scenario())


def test_export_only_public_fields_and_detached_tasks_cannot_rewrite_closed_trace():
    async def scenario():
        entered = asyncio.Event()
        release = asyncio.Event()
        background = []

        @trace_tool
        async def unjoined(api_key):
            entered.set()
            await release.wait()
            return {"private_key": "fixture-key"}

        @trace_tool
        def lookup(query, authorization):
            return {
                "visible": query,
                "internal_token": "fixture-token",
                "reasoning_content": "private-thought-marker",
            }

        class Session:
            async def respond(self, message):
                background.append(asyncio.create_task(unjoined("embedded-secret")))
                await entered.wait()
                value = lookup("vpn", "header-secret")
                return {**value, "answer": "<think>hidden-block</think>Ready"}

        checked = await Runner(RunOptions(), agent_factory=Session).run_case(
            case("public", "password=prompt-secret")
        )
        before = checked.model_dump_json()
        release.set()
        await asyncio.gather(*background)
        assert checked.model_dump_json() == before
        for secret in (
            "fixture-key",
            "fixture-token",
            "private-thought-marker",
            "embedded-secret",
            "header-secret",
            "hidden-block",
            "prompt-secret",
        ):
            assert secret not in before
        assert checked.output["visible"] == "vpn"

    asyncio.run(scenario())


def test_redaction_masks_known_secrets_and_hides_provider_reasoning_blocks():
    exported = public_value(
        {
            "name/provider-key-123": "Saw provider-key-123",
            "passphrase": "unencrypted-phrase",
            "items": [
                {
                    "type": "reasoning",
                    "content": [{"type": "reasoning_text", "text": "hidden-analysis"}],
                },
                {
                    "role": "assistant",
                    "channel": "analysis",
                    "content": "hidden-channel",
                },
                {"type": "output_text", "text": "Public answer"},
            ],
        },
        sensitive_literal="provider-key-123",
    )
    payload = json.dumps(exported)
    assert "Public answer" in payload
    for secret in (
        "provider-key-123",
        "unencrypted-phrase",
        "hidden-analysis",
        "hidden-channel",
    ):
        assert secret not in payload


def test_a_serialized_json_string_follows_the_same_public_fields_contract():
    serialized = json.dumps(
        {
            "answer": "VPN restored",
            "reasoning_content": "hidden-provider-workpad",
            "password": "opaque-password",
        }
    )
    result = json.loads(public_value(serialized))
    assert result == {"answer": "VPN restored", "password": "[redacted]"}
    assert public_value('{"answer":"OK"}') == '{"answer":"OK"}'
    duplicate = '{"answer":"sk-private-fixture-key","answer":"OK"}'
    assert "sk-private-fixture-key" not in public_value(duplicate)


def test_turns_follow_each_task_and_keep_text_distinct_from_structured_replies():
    async def scenario():
        release = asyncio.Event()

        @trace_tool(actor="specialist")
        async def report():
            return {"public": True}

        async def worker_from_first_turn():
            await release.wait()
            record_decision("Follow-up from first turn", actor="specialist")
            await report()
            record_usage(input_tokens=3, output_tokens=1, actor="specialist")

        class Session:
            async def respond(self, message):
                if message == "one":
                    self.job = asyncio.create_task(worker_from_first_turn())
                    return '{"answer":"literal text"}'
                release.set()
                await self.job
                record_decision("Finish second turn", actor="agent")
                return {"answer": "structured reply"}

        runner = Runner(RunOptions(), agent_factory=Session)
        result = await runner.run_case(case("turns", "one", "two"))
        assert result.status == "passed"
        assert [s.turn for s in result.steps if s.kind == "prompt"] == [1, 2]
        first, second = [s for s in result.steps if s.kind == "response"]
        assert (first.turn, first.content_format, first.content) == (
            1,
            "text",
            '{"answer":"literal text"}',
        )
        assert (second.turn, second.content_format, json.loads(second.content)) == (
            2,
            "json",
            result.output,
        )
        assert all(s.turn == 1 for s in result.steps if s.actor == "specialist")
        assert any(
            s.turn == 2 and s.content == "Finish second turn" for s in result.steps
        )
        assert result.input_tokens == 3 and result.output_tokens == 1

    asyncio.run(scenario())


def test_redacted_response_remains_valid_replayable_json():
    class Adapter:
        async def respond(self, _message):
            return {"answer": "Ready", "password": "secret-value"}

    result = asyncio.run(
        Runner(RunOptions(), agent_factory=Adapter).run_case(case("json", "go"))
    )
    (response,) = [step for step in result.steps if step.kind == "response"]
    assert json.loads(response.content) == result.output


def test_public_token_counts_preserve_schema_and_tool_argument_types():
    class Adapter:
        async def respond(self, _message):
            record_tool("allocate", {"max_tokens": 128})
            record_tool("allocate", {"max_tokens": 256})
            return {"remaining_tokens": 12, "access_token": "fixture-key"}

    golden = GoldenCase(
        id="token-counts", title="Token counts", category="adapter", turns=["go"],
        expected={
            "max_repeats": 1,
            "tools": [
                {"name": "allocate", "arguments": {"max_tokens": 128}},
                {"name": "allocate", "arguments": {"max_tokens": 256}},
            ],
            "output_schema": {
                "properties": {"remaining_tokens": {"type": "integer"}},
                "required": ["remaining_tokens"],
            },
        },
    )
    result = asyncio.run(Runner(RunOptions(), agent_factory=Adapter).run_case(golden))
    assert result.status == "passed"
    assert result.output == {"remaining_tokens": 12, "access_token": "[redacted]"}
    assert public_value({"max_tokens": "opaque-string"}) == {"max_tokens": "[redacted]"}


def test_model_facing_pagination_cursors_remain_usable_in_serialized_results():
    result = '{"NextPageToken":"cursor-next","access_token":"opaque-key",' \
        '"NextToken":"cursor-listing","next_token":"cursor-nested",' \
        '"prev_page_token":"cursor-previous","continuation_token":"known-fixture-key"}'
    assert set(json.loads(public_value(result)).values()) == {"[redacted]"}
    assert json.loads(public_value(
        result, sensitive_literal="known-fixture-key", preserve_pagination_tokens=True,
    )) == {
        "NextPageToken": "cursor-next",
        "NextToken": "cursor-listing",
        "next_token": "cursor-nested",
        "prev_page_token": "cursor-previous",
        "access_token": "[redacted]",
        "continuation_token": "[redacted]",
    }


def test_public_token_limits_and_nested_usage_details_remain_numeric():
    settings = {
        "max_input_tokens": 120,
        "max_output_tokens": 60,
        "max_completion_tokens": 50,
        "usage": {
            "completion_tokens_details": {
                "audio_tokens": 7,
                "reasoning_tokens": 8,
                "accepted_prediction_tokens": 9,
                "rejected_prediction_tokens": 3,
            },
        },
    }
    metrics = {**settings, "reasoning_content": "synthetic private text"}
    assert public_value(metrics) == settings
    assert public_value({"reasoning_tokens": "not a count"}) == {}


def test_bound_executor_callbacks_keep_turns_and_isolate_closed_attempts():
    from backend.app.core.tracer import bind_trace_context

    async def scenario():
        callbacks = []
        barrier = Barrier(2, timeout=5)

        @trace_tool
        def lookup(message):
            barrier.wait()
            return f"{message}:{current_evaluation_id()}"

        def finish_later():
            record_decision("expired callback")
            return current_evaluation_id()

        class Adapter:
            async def respond(self, message):
                loop = asyncio.get_running_loop()
                callback = bind_trace_context(lookup)
                first, second = await asyncio.gather(
                    loop.run_in_executor(None, callback, message),
                    loop.run_in_executor(None, callback, message),
                )
                assert first == second == f"{message}:{current_evaluation_id()}"
                callbacks.append(bind_trace_context(finish_later))
                return message

        runner = Runner(RunOptions(concurrency=2), agent_factory=Adapter)
        results = await runner.run_cases([
            case("first", "first-a", "first-b"), case("second", "second-a", "second-b"),
        ])
        loop = asyncio.get_running_loop()
        finished_ids = await asyncio.gather(*(
            loop.run_in_executor(None, callback) for callback in callbacks
        ))
        assert finished_ids == [None] * len(callbacks)
        for result in results:
            calls = [step for step in result.steps if step.kind == "tool"]
            assert result.status == "passed"
            assert [step.turn for step in calls] == [1, 1, 2, 2]
            assert [step.tool.arguments["message"] for step in calls] == [
                f"{result.case_id}-a", f"{result.case_id}-a", f"{result.case_id}-b", f"{result.case_id}-b",
            ]
            assert [step.index for step in result.steps] == list(range(len(result.steps)))
            assert all(step.content != "expired callback" for step in result.steps)
        assert results[0].steps[1].tool.result != results[1].steps[1].tool.result

    asyncio.run(scenario())


def test_unwrap_traced_tool_keeps_binding_and_other_wrappers():
    from backend.app.core.tracer import unwrap_traced_tool

    def decorator(handler):
        @wraps(handler)
        def wrapped(*args, **kwargs):
            return handler(*args, **kwargs) + "!"
        return wrapped

    class Tools:
        text = "hello"

        @trace_tool
        @decorator
        def inner(self, message):
            return self.text + message

        @decorator
        @trace_tool
        def outer(self, message):
            return self.text + message

    async def scenario():
        tools = Tools()

        class Session:
            async def respond(self, message):
                inner = unwrap_traced_tool(tools.inner)
                outer = unwrap_traced_tool(tools.outer)
                assert inner.__self__ is tools and inner.__name__ == "inner"
                assert outer == tools.outer
                return [inner(message), outer(message)]

        result = await Runner(RunOptions(), agent_factory=Session).run_case(case("unwrap", " world"))
        assert result.output == ["hello world!", "hello world!"]
        assert [s.tool.name for s in result.steps if s.tool] == ["outer"]

    asyncio.run(scenario())


def test_adapter_can_suppress_only_the_handler_trace_through_outer_wrappers():
    from backend.app.core.tracer import suppress_traced_handler

    @trace_tool
    def nested(message):
        return message

    def decorate(handler):
        @wraps(handler)
        def outer(*args, **kwargs):
            return handler(*args, **kwargs).upper()
        return outer

    class Tools:
        @decorate
        @trace_tool
        def search(self, prefix, message):
            return nested(prefix + message)

    class Session:
        async def respond(self, message):
            handler = partial(Tools().search, "found ")
            with suppress_traced_handler(handler):
                reply = await asyncio.to_thread(handler, message)
            handler(message)
            return reply

    result = asyncio.run(Runner(RunOptions(), agent_factory=Session).run_case(case("suppress", "query")))
    assert result.output == "FOUND QUERY"
    assert [s.tool.name for s in result.steps if s.tool] == ["nested", "search", "nested"]


def test_measured_trace_intervals_survive_round_trip_and_legacy_records_load():
    @trace_tool
    async def span():
        await asyncio.sleep(0.02)

    class Adapter:
        async def respond(self, _message):
            await span()
            started = perf_counter()
            await asyncio.sleep(0.02)
            duration_ms = (perf_counter() - started) * 1000
            record_tool("callback", {}, duration_ms=duration_ms)
            return "ready"

    result = asyncio.run(Runner(RunOptions(), agent_factory=Adapter).run_case(case("timing", "go")))
    prompt, tool_span, callback, response = [
        TrajectoryStep.model_validate_json(s.model_dump_json()) for s in result.steps
    ]
    assert prompt.started_ms is None
    assert tool_span.started_ms == tool_span.elapsed_ms
    assert tool_span.duration_ms >= 15
    assert callback.duration_ms >= 15
    assert callback.started_ms + callback.duration_ms == pytest.approx(callback.elapsed_ms, abs=1)
    assert response.started_ms == pytest.approx(prompt.elapsed_ms, abs=1)
    assert response.duration_ms >= 30
    assert response.started_ms + response.duration_ms == pytest.approx(response.elapsed_ms, abs=1)
    historic = TrajectoryStep.model_validate({"kind": "response", "index": 1, "elapsed_ms": 46, "duration_ms": 40})
    assert historic.started_ms is None


def test_idempotency_id_is_opaque_unique_per_evaluation_and_stable_on_retry():
    from uuid import UUID

    from backend.app.core.tracer import current_evaluation_id

    async def scenario():
        seen = []
        transactions = {}

        class Create:
            async def respond(self, _message):
                identity = current_evaluation_id()
                seen.append(identity)
                if identity not in transactions:
                    transactions[identity] = "created"
                    raise ConnectionError("response lost after creation")
                return transactions[identity]

        runner = Runner(RunOptions(retries=1), agent_factory=Create)
        item = case("private-case-identifier", "create")
        assert current_evaluation_id() is None
        results = await runner.run_cases([item, item])
        assert all(r.status == "passed" and r.attempts == 2 for r in results)
        assert len(seen) == 4 and len(transactions) == 2
        assert all(
            seen.count(key) == 2 and UUID(key).version == 4 for key in transactions
        )
        assert current_evaluation_id() is None

    asyncio.run(scenario())


def test_current_remaining_timeout_tracks_active_attempt_deadline():
    from time import perf_counter

    from backend.app.core.tracer import AttemptTrace, current_remaining_timeout

    assert current_remaining_timeout() is None

    sync_trace = AttemptTrace(1, perf_counter(), 0, "eval-1", deadline=1e9)
    with sync_trace.capture():
        assert current_remaining_timeout() is None

    observed = []

    class Probe:
        async def respond(self, _message):
            observed.append(current_remaining_timeout())
            return "ok"

    async def scenario():
        no_deadline = AttemptTrace(1, perf_counter(), 0, "eval-2")
        with no_deadline.capture():
            assert current_remaining_timeout() is None

        expired = AttemptTrace(
            1, perf_counter(), 0, "eval-3", deadline=asyncio.get_running_loop().time() - 5
        )
        with expired.capture():
            assert current_remaining_timeout() == 0.001

        runner = Runner(RunOptions(timeout_s=90, retries=0), agent_factory=Probe)
        res = await runner.run_case(case("ok", "go"))
        assert res.status == "passed"
        assert len(observed) == 1 and observed[0] is not None
        assert 30 < observed[0] <= 90

    asyncio.run(scenario())
    assert current_remaining_timeout() is None
