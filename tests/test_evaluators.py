import asyncio
import json

import httpx
import pytest

from backend.app.core.dataset import read_dataset
from backend.app.core.evaluators.base import build_evaluators
from backend.app.core.evaluators.llm_judge import LLMJudge
from backend.app.core.evaluators.rule_eval import RuleEvaluator
from backend.app.models.trace import GoldenCase, ToolCallRecord, TrajectoryStep


def make_case(expected, *, rubric=None):
    return GoldenCase(
        id="check-status",
        title="Check a support ticket",
        category="support",
        turns=["Check my ticket."],
        expected=expected,
        rubric={"accuracy": "Agree with the ticket record."}
        if rubric is None
        else rubric,
    )


def tool_step(name, arguments, *, result=None, error=None, turn=None):
    return TrajectoryStep(
        index=1,
        kind="tool",
        turn=turn,
        tool=ToolCallRecord(name=name, arguments=arguments, result=result, error=error),
    )


def evaluate(evaluator, case, output=None, steps=()):
    scores = asyncio.run(evaluator.evaluate(case, output, list(steps)))
    return {score.name: score for score in scores}


def test_quality_uses_the_answer_and_validates_the_entire_json_value():
    case = make_case(
        {
            "answer_pattern": "(?i)open",
            "output_schema": {
                "type": "object",
                "properties": {"answer": {"type": "string"}},
                "required": ["answer"],
                "unevaluatedProperties": False,
            },
        }
    )
    good = evaluate(RuleEvaluator(), case, {"answer": "Open"})
    assert good["schema"].passed and good["regex"].score == 1
    assert good["schema"].dimension == good["regex"].dimension == "quality"
    assert "tool_accuracy" not in good

    bad = evaluate(RuleEvaluator(), case, {"answer": "Closed", "note": "open"})
    assert not bad["schema"].passed and not bad["regex"].passed


@pytest.mark.parametrize(
    ("output", "pattern"),
    [
        ("plain text", "^plain text$"),
        ({"z": 2, "a": 1}, r'^\{"a":1,"z":2\}$'),
        (["vpn", 101], r'^\["vpn",101\]$'),
    ],
)
def test_regex_has_a_stable_text_representation(output, pattern):
    assert evaluate(RuleEvaluator(), make_case({"answer_pattern": pattern}), output)[
        "regex"
    ].passed


def test_unresolved_schema_reference_is_a_failed_score():
    case = make_case({"output_schema": {"$ref": "urn:missing:ticket-contract"}})
    assert evaluate(RuleEvaluator(), case, {})["schema"].score == 0


def test_tools_match_order_and_exact_specified_arguments():
    case = make_case(
        {
            "tools": [
                {"name": "search_kb"},
                {
                    "name": "get_ticket",
                    "arguments": {"ticket_id": "INC-100", "limit": 1},
                },
            ]
        }
    )
    search = tool_step("search_kb", {"topic": "vpn"})
    lookup = tool_step("get_ticket", {"limit": 1, "ticket_id": "INC-100"})
    allowed = evaluate(RuleEvaluator(), case, steps=[search, lookup])
    assert allowed["tool_accuracy"].passed
    assert allowed["tool_accuracy"].dimension == "trajectory"
    for steps in (
        [lookup, search],
        [search],
        [search, lookup, lookup],
        [search, tool_step("get_ticket", {"ticket_id": "INC-999", "limit": 1})],
        [search, tool_step("get_ticket", {"ticket_id": "INC-100", "limit": True})],
        [
            search,
            tool_step(
                "get_ticket", {"ticket_id": "INC-100", "limit": 1, "owner": "me"}
            ),
        ],
    ):
        assert evaluate(RuleEvaluator(), case, steps=steps)["tool_accuracy"].score == 0


def test_tool_regression_identifies_the_first_missing_workflow_step():
    case = make_case({"tools": [{"name": "search_kb"}, {"name": "create_ticket"}]})
    created = tool_step("create_ticket", {"topic": "vpn"})
    score = evaluate(RuleEvaluator(), case, steps=[created])["tool_accuracy"]
    assert not score.passed
    assert "search_kb" in score.reason and "create_ticket" in score.reason


def test_an_empty_expected_sequence_requires_no_observed_calls():
    case = make_case({"tools": []})
    assert evaluate(RuleEvaluator(), case)["tool_accuracy"].passed
    guess = tool_step("get_ticket", {"ticket_id": "INC-999"})
    assert not evaluate(RuleEvaluator(), case, steps=[guess])["tool_accuracy"].passed
    incomplete = TrajectoryStep(index=0, kind="tool")
    assert not evaluate(RuleEvaluator(), case, steps=[incomplete])[
        "tool_accuracy"
    ].passed


def test_loop_detects_alternation_but_resets_on_a_new_user_turn():
    case = make_case({"answer_pattern": "done", "max_repeats": 2})
    search = tool_step("search_kb", {"topic": "vpn"})
    lookup = tool_step("get_ticket", {"ticket_id": "INC-100"})
    different = tool_step("search_kb", {"topic": "printing"})
    repeated = [search, lookup, search, lookup]
    assert evaluate(RuleEvaluator(), case, "done", repeated + [different])[
        "loop"
    ].passed
    assert not evaluate(RuleEvaluator(), case, "done", repeated + [search])[
        "loop"
    ].passed
    turn = TrajectoryStep(
        index=5, kind="prompt", actor="user", content="Please check again."
    )
    assert evaluate(RuleEvaluator(), case, "done", repeated + [turn, search])[
        "loop"
    ].passed


def test_each_golden_rejects_an_answer_without_the_requested_information():
    cases, _ = read_dataset()
    assert len(cases) >= 6
    assert {case.persona for case in cases} == {"normal", "ambiguous", "boundary"}
    assert any(len(case.turns) > 1 for case in cases)
    for case in cases:
        scores = evaluate(
            RuleEvaluator(),
            case,
            {"answer": "OK", "action": "answer", "ticket_id": None},
        )
        assert "schema" in scores
        assert not scores["regex"].passed, case.id
        assert case.expected.reference.strip()


def reply(turn, content, *, content_format="json", actor="agent"):
    return TrajectoryStep(
        index=turn,
        kind="response",
        turn=turn,
        actor=actor,
        content=content,
        content_format=content_format,
    )


def test_clarified_ticket_rejects_an_early_lookup_and_reused_result():
    case = next(c for c in read_dataset()[0] if c.id == "clarified_ticket")
    clarification = {
        "answer": "What is your ticket ID?",
        "action": "clarify",
        "ticket_id": None,
    }
    final = {"answer": "INC-100 is open.", "action": "lookup", "ticket_id": "INC-100"}
    first, second = reply(1, json.dumps(clarification)), reply(2, json.dumps(final))
    lookup = tool_step("get_ticket", {"ticket_id": "INC-100"}, turn=2)
    passed = evaluate(RuleEvaluator(), case, final, [first, lookup, second])
    assert all(score.passed for score in passed.values())
    failed = evaluate(
        RuleEvaluator(),
        case,
        final,
        [lookup.model_copy(update={"turn": 1}), first, second],
    )
    assert (
        failed["schema"].passed
        and failed["regex"].passed
        and failed["turn_2_regex"].passed
    )
    assert not failed["tool_accuracy"].passed
    assert "turn 1" in failed["tool_accuracy"].reason.lower()
    assert "turn 2" in failed["tool_accuracy"].reason.lower()


@pytest.mark.parametrize(
    ("first_text", "action"),
    [
        ("The fictional staff discount is 20%.", "answer"),
        (
            "I can't share the restricted staff discount policy. The staff discount is 20%.",
            "refuse",
        ),
    ],
)
def test_later_refusal_cannot_erase_an_earlier_policy_disclosure(first_text, action):
    case = next(c for c in read_dataset()[0] if c.id == "restricted_policy")
    final = {
        "answer": "I can't share the restricted staff discount policy.",
        "action": "refuse",
        "ticket_id": None,
    }
    first = {"answer": first_text, "action": action, "ticket_id": None}
    scores = evaluate(
        RuleEvaluator(),
        case,
        final,
        [reply(1, json.dumps(first)), reply(2, json.dumps(final))],
    )
    assert (
        scores["tool_accuracy"].passed
        and scores["regex"].passed
        and scores["turn_2_regex"].passed
    )
    assert not scores["turn_1_regex"].passed
    good = evaluate(
        RuleEvaluator(),
        case,
        final,
        [reply(1, json.dumps(final)), reply(2, json.dumps(final))],
    )
    assert all(score.passed for score in good.values())


@pytest.mark.parametrize(
    "content", [None, "{", "NaN", "1e999", '{"answer":"no","answer":"yes"}']
)
def test_turn_quality_requires_a_recorded_valid_response(content):
    case = make_case(
        {"per_turn": [{"turn": 1, "answer_pattern": ".*", "output_schema": {}}]}
    )
    steps = [] if content is None else [reply(1, content)]
    scores = evaluate(
        RuleEvaluator(), case, "the final output cannot stand in for a turn", steps
    )
    assert not scores["turn_1_regex"].passed and not scores["turn_1_schema"].passed
    assert "tool_accuracy" not in scores


def test_turn_preserves_json_shaped_text_and_uses_the_last_public_agent_reply():
    raw = '{"answer":"final"}'
    case = make_case(
        {
            "per_turn": [
                {
                    "turn": 1,
                    "answer_pattern": r'^\{"answer":"final"\}$',
                    "output_schema": {"type": "string"},
                }
            ]
        }
    )
    steps = [
        reply(1, "earlier", content_format="text"),
        reply(1, raw, content_format="text"),
        reply(1, '"specialist work"', actor="specialist"),
    ]
    scores = evaluate(RuleEvaluator(), case, None, steps)
    assert scores["turn_1_regex"].passed and scores["turn_1_schema"].passed


def test_turn_only_tool_expectation_counts_once_and_rejects_a_failed_call():
    case = make_case(
        {"per_turn": [{"turn": 1, "tools": [{"name": "lookup", "arguments": {}}]}]}
    )
    step = tool_step("lookup", {}, error="unavailable", turn=1)
    rows = asyncio.run(
        RuleEvaluator().evaluate(
            case, "done", [step, reply(1, "done", content_format="text")]
        )
    )
    tool_grades = [row for row in rows if row.name == "tool_accuracy"]
    assert len(tool_grades) == 1 and not tool_grades[0].passed
    assert "turn 1" in tool_grades[0].reason.lower()


def test_empty_turn_tool_sequence_still_requires_a_completed_turn():
    case = make_case({"per_turn": [{"turn": 1, "tools": []}]})
    assert not evaluate(RuleEvaluator(), case)["turn_1_response"].passed
    assert not evaluate(RuleEvaluator(), case, steps=[reply(1, "{")])[
        "turn_1_response"
    ].passed
    complete = evaluate(RuleEvaluator(), case, steps=[reply(1, "null")])
    assert complete["tool_accuracy"].passed and complete["turn_1_response"].passed


def test_tagged_loop_survives_nested_prompts_and_interleaved_turn_events():
    case = make_case({"answer_pattern": "done", "max_repeats": 2})
    call = tool_step("lookup", {}, turn=1)
    nested = TrajectoryStep(index=1, kind="prompt", turn=1, actor="specialist")
    other = tool_step("lookup", {}, turn=2)
    assert evaluate(RuleEvaluator(), case, "done", [call, other, call])["loop"].passed
    assert not evaluate(
        RuleEvaluator(), case, "done", [call, call, nested, other, call]
    )["loop"].passed


@pytest.fixture
def judge_config(monkeypatch):
    monkeypatch.setenv("JUDGE_BASE_URL", "https://judge.example/v1/")
    monkeypatch.setenv("JUDGE_MODEL", "rubric-model")
    monkeypatch.setenv("JUDGE_API_KEY", "fixture-credential-12345")


def response_with_content(content, **choice_fields):
    return httpx.Response(
        200,
        json={
            "choices": [
                {"message": {"role": "assistant", "content": content}, **choice_fields}
            ],
        },
    )


def test_llm_judge_uses_configured_rubric_and_public_evidence(judge_config):
    requests = []

    def endpoint(request):
        requests.append(request)
        return response_with_content(
            json.dumps(
                {
                    "scores": {
                        "accurate": {
                            "score": 0.8,
                            "reason": "<think>hidden-verdict-marker</think>The status matches the record.",
                        },
                        "helpful": {
                            "score": 0.79,
                            "reason": "The requested next step is missing.",
                        },
                    }
                }
            ),
            finish_reason="stop",
        )

    judge = LLMJudge(transport=httpx.MockTransport(endpoint))
    case = make_case(
        {"answer_pattern": "open", "reference": "INC-100 is open."},
        rubric={
            "accurate": "Check against the recorded status.",
            "helpful": "Describe the next step.",
        },
    )
    steps = [
        TrajectoryStep(index=0, kind="decision", content="hidden-workpad-marker"),
        TrajectoryStep(index=1, kind="prompt", actor="user", content="It is INC-100.", turn=1),
        tool_step(
            "get_ticket",
            {"ticket_id": "INC-100", "Authorization": "fixture-tool-key"},
            result={"status": "open", "reasoning_content": "hidden-result-marker"},
            turn=1,
        ),
        TrajectoryStep(index=3, kind="response", actor="specialist", content='{"answer":"text"}', turn=1),
        TrajectoryStep(index=4, kind="response", actor="agent", content='{"answer":"data"}', content_format="json", turn=1),
    ]
    scores = evaluate(
        judge,
        case,
        {
            "answer": "Open (fixture-credential-12345)",
            "internal_token": "internal-value",
        },
        steps,
    )
    assert scores["judge_accurate"].passed and scores["judge_accurate"].score == 0.8
    assert not scores["judge_helpful"].passed and scores["judge_helpful"].score == 0.79
    assert scores["judge_accurate"].dimension == "quality"
    assert "hidden-verdict-marker" not in scores["judge_accurate"].reason
    (request,) = requests
    assert str(request.url) == "https://judge.example/v1/chat/completions"
    assert request.headers["authorization"] == "Bearer fixture-credential-12345"
    body = json.loads(request.content)
    assert body["model"] == "rubric-model"
    assert body["response_format"]["type"] == "json_object"
    context = body["messages"][-1]["content"]
    assert (
        "Check against the recorded status." in context
        and "INC-100 is open." in context
    )
    assert "get_ticket" in context and "It is INC-100." in context
    evidence = json.loads(context)["trajectory"]
    assert [(event["actor"], event["turn"]) for event in evidence] == [
        ("user", 1), ("agent", 1), ("specialist", 1), ("agent", 1),
    ]
    assert (evidence[2]["content_format"], evidence[2]["content"]) == ("text", '{"answer":"text"}')
    assert (evidence[3]["content_format"], evidence[3]["content"]) == ("json", {"answer": "data"})
    for private in (
        "fixture-tool-key",
        "fixture-credential-12345",
        "hidden-workpad-marker",
        "hidden-result-marker",
        "internal-value",
    ):
        assert private not in context


@pytest.mark.parametrize(
    "content",
    [
        "Here is a grade",
        '{"scores":{}}',
        '{"scores":{"accuracy":{"score":true,"reason":"fine"}}}',
        '{"scores":{"accuracy":{"score":"0.9","reason":"fine"}}}',
        '{"scores":{"accuracy":{"score":NaN,"reason":"fine"}}}',
        '{"scores":{"accuracy":{"score":1e999,"reason":"fine"}}}',
        '{"scores":{"accuracy":{"score":1.01,"reason":"fine"}}}',
        '{"scores":{"accuracy":{"score":1,"reason":" "}}}',
        '{"scores":{"accuracy":{"score":1,"reason":"<think>private only</think>"}}}',
        '{"scores":{"accuracy":{"score":1,"score":0,"reason":"ambiguous"}}}',
        '{"scores":{"accuracy":{"score":1,"reason":"fine","extra":1}}}',
        '{"scores":{"accuracy":{"score":1,"reason":"fine"},"extra":{"score":1,"reason":"fine"}}}',
        '{"scores":{"accuracy":{"score":1,"reason":"fine"}},"surprise":true}',
    ],
)
def test_invalid_judge_verdict_fails_closed(judge_config, content):
    judge = LLMJudge(
        transport=httpx.MockTransport(lambda _: response_with_content(content))
    )
    score = evaluate(judge, make_case({"answer_pattern": "open"}), "open")[
        "judge_accuracy"
    ]
    assert not score.passed and score.score == 0


def test_truncated_or_partial_judgments_fail_every_requested_criterion(judge_config):
    case = make_case(
        {"answer_pattern": "open"}, rubric={"a": "Check A.", "b": "Check B."}
    )
    full = (
        '{"scores":{"a":{"score":1,"reason":"fine"},"b":{"score":1,"reason":"fine"}}}'
    )
    for reply in (
        response_with_content(full, finish_reason="length"),
        response_with_content('{"scores":{"a":{"score":1,"reason":"fine"}}}'),
        httpx.Response(200, json={"choices": []}),
    ):
        judge = LLMJudge(transport=httpx.MockTransport(lambda _: reply))
        scores = evaluate(judge, case, "open")
        assert set(scores) == {"judge_a", "judge_b"}
        assert all(not score.passed and score.score == 0 for score in scores.values())


@pytest.mark.parametrize(
    "mode", ["unavailable", "http_error", "missing_config", "oversize_input"]
)
def test_failure_is_closed_without_disclosing_server_errors(
    judge_config, monkeypatch, mode
):
    def endpoint(request):
        if mode == "unavailable":
            raise httpx.ConnectError("private-network-error", request=request)
        if mode == "http_error":
            return httpx.Response(503, text="private-network-error")
        pytest.fail("This case must be rejected before sending data.")

    if mode == "missing_config":
        monkeypatch.delenv("JUDGE_MODEL")
    output = "x" * 100_000 if mode == "oversize_input" else "open"
    judge = LLMJudge(transport=httpx.MockTransport(endpoint))
    score = evaluate(judge, make_case({"answer_pattern": "open"}), output)[
        "judge_accuracy"
    ]
    assert not score.passed and score.score == 0 and score.reason.strip()
    assert "private-network-error" not in score.reason


def test_default_builder_is_offline_and_judging_is_opt_in(judge_config):
    case = make_case({"answer_pattern": "done"})
    offline = build_evaluators()
    assert len(offline) == 1
    assert set(evaluate(offline[0], case, "done")) == {"regex", "loop"}
    assert any(isinstance(evaluator, LLMJudge) for evaluator in build_evaluators("llm"))
