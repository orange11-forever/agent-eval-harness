import hashlib
import json
from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from backend.app.core.dataset import case_preview, filter_cases, read_dataset, subset_digest
from backend.app.db.database import RunRow, summary as db_summary
from backend.app.models.trace import GoldenCase, RunOptions


def test_input_errors_identify_line_and_duplicate(tmp_path):
    path = tmp_path / "cases.jsonl"
    case = {"id": "one", "title": "One", "category": "single", "turns": ["Hi"], "expected": {"tools": []}}
    line = json.dumps(case)
    path.write_text(f"{line}\n{line}\n", encoding="utf-8")
    with pytest.raises(ValueError, match=":2: duplicate case ID one"):
        read_dataset(path)
    case["expected"] = {"answer_pattern": "["}
    path.write_text(json.dumps(case), encoding="utf-8")
    with pytest.raises(ValueError, match=":1:.*answer_pattern"):
        read_dataset(path)
    path.write_text("\n", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        read_dataset(path)


def test_filter_cases_and_subset_digest_semantics():
    c1 = GoldenCase.model_validate({
        "id": "case-1",
        "title": "Case 1",
        "category": "search",
        "persona": "normal",
        "tags": ["smoke", "fast"],
        "turns": ["Find item"],
        "expected": {
            "tools": [{"name": "search_docs"}, {"name": "read_doc"}],
            "output_schema": {"type": "object"},
            "reference": "Expected ref",
        },
        "rubric": {"factuality": "Accurate", "style": "Clear"},
    })
    c2 = GoldenCase.model_validate({
        "id": "case-2",
        "title": "Case 2",
        "category": "write",
        "persona": "boundary",
        "tags": ["smoke", "write"],
        "turns": ["Turn 1", "Turn 2"],
        "expected": {
            "per_turn": [
                {"turn": 1, "tools": [{"name": "check_auth"}]},
                {"turn": 2, "answer_pattern": r"done", "tools": [{"name": "save_file"}]},
            ],
        },
    })
    c3 = GoldenCase.model_validate({
        "id": "case-3",
        "title": "Case 3",
        "category": "search",
        "persona": "ambiguous",
        "tags": ["slow"],
        "turns": ["Clarify"],
        "expected": {"answer_pattern": "clarify"},
    })
    all_cases = [c1, c2, c3]

    # Within-axis OR and cross-axis AND
    filtered = filter_cases(
        all_cases,
        categories=["search", "write"],
        tags=["smoke"],
        personas=["normal", "boundary"],
    )
    assert [c.id for c in filtered] == ["case-1", "case-2"]

    # Preserves original dataset order even when case_ids is out of order
    reordered = filter_cases(all_cases, case_ids=["case-3", "case-1"])
    assert [c.id for c in reordered] == ["case-1", "case-3"]

    # Unknown case ID and empty match errors
    with pytest.raises(ValueError, match="Unknown case ID"):
        filter_cases(all_cases, case_ids=["case-1", "missing-id"])
    with pytest.raises(ValueError, match="No cases matched"):
        filter_cases(all_cases, categories=["search"], personas=["boundary"])

    # subset_digest semantics
    raw_sha = "a" * 64
    assert subset_digest(all_cases, list(all_cases), raw_sha) == raw_sha
    sub_sha = subset_digest(all_cases, [c1, c3], raw_sha)
    assert sub_sha != raw_sha
    expected_sub_sha = hashlib.sha256(
        b"subset:v1\n" + raw_sha.encode("ascii") + b"\ncase-1\ncase-3"
    ).hexdigest()
    assert sub_sha == expected_sub_sha
    assert subset_digest(all_cases, [c3, c1], raw_sha) != sub_sha

    # case_preview extraction (top-level tools vs per_turn tools)
    p1 = case_preview(c1)
    assert p1.expected_tools == ["search_docs", "read_doc"]
    assert p1.tags == ["smoke", "fast"]
    assert p1.has_output_schema is True
    assert p1.has_answer_pattern is False
    assert p1.per_turn_count == 0
    assert p1.rubric_keys == ["factuality", "style"]
    assert p1.reference == "Expected ref"

    p2 = case_preview(c2)
    assert p2.expected_tools == ["check_auth", "save_file"]
    assert p2.has_output_schema is False
    assert p2.has_answer_pattern is True
    assert p2.per_turn_count == 2
    assert p2.reference == ""


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_read_dataset_keeps_unicode_separators_within_the_json_record(tmp_path, newline):
    path = tmp_path / "cases.jsonl"
    message = "First\nSecond\rThird\u2028Fourth\u2029Fifth\u0085Sixth"
    case = {"id": "first", "title": "One", "category": "single", "turns": [message], "expected": {"tools": []}}
    first = json.dumps(case, ensure_ascii=False)
    second = json.dumps({**case, "id": "second"})
    raw = f"\ufeff{first}{newline}{newline}{second}{newline}".encode("utf-8")
    path.write_bytes(raw)

    cases, digest = read_dataset(path)
    assert [item.id for item in cases] == ["first", "second"]
    assert [item.turns for item in cases] == [[message], [message]]
    assert digest == hashlib.sha256(raw).hexdigest()


def test_read_dataset_rejects_blank_category(tmp_path):
    path = tmp_path / "cases.jsonl"
    case = {"id": "one", "title": "One", "category": " \t ", "turns": ["Hi"], "expected": {"tools": []}}
    path.write_text(json.dumps(case), encoding="utf-8")
    with pytest.raises(ValueError, match=r":1:.*category"):
        read_dataset(path)


def test_run_options_filters_and_legacy_db_summary():
    opts = RunOptions(
        dataset="smoke_cases",
        categories=[" search ", "write", "search"],
        tags=["  smoke  ", "smoke", "core "],
        personas=["normal", "boundary", "normal"],
        case_ids=[" c1 ", "c2", "c1"],
    )
    assert opts.dataset == "smoke_cases"
    assert opts.categories == ["search", "write"]
    assert opts.tags == ["smoke", "core"]
    assert opts.personas == ["normal", "boundary"]
    assert opts.case_ids == ["c1", "c2"]
    assert opts.has_subset_filters() is True
    assert RunOptions().has_subset_filters() is False

    with pytest.raises(ValidationError):
        RunOptions(dataset="../evil")
    with pytest.raises(ValidationError):
        RunOptions(dataset="good\n")
    with pytest.raises(ValidationError):
        RunOptions(tags=["   "])
    with pytest.raises(ValidationError):
        RunOptions(categories=[""])
    with pytest.raises(ValidationError):
        RunOptions(case_ids=["  "])

    # GoldenCase.tags validation and default
    legacy_case = GoldenCase.model_validate({
        "id": "legacy",
        "title": "Legacy",
        "category": "single",
        "turns": ["Hi"],
        "expected": {"tools": []},
    })
    assert legacy_case.tags == []
    tagged_case = GoldenCase.model_validate({
        "id": "tagged",
        "title": "Tagged",
        "category": "single",
        "tags": [" alpha ", "beta", "alpha"],
        "turns": ["Hi"],
        "expected": {"tools": []},
    })
    assert tagged_case.tags == ["alpha", "beta"]
    with pytest.raises(ValidationError):
        GoldenCase.model_validate({
            "id": "bad-tag",
            "title": "Bad Tag",
            "category": "single",
            "tags": ["   "],
            "turns": ["Hi"],
            "expected": {"tools": []},
        })
    with pytest.raises(ValidationError):
        GoldenCase.model_validate({
            "id": "long-tag",
            "title": "Long Tag",
            "category": "single",
            "tags": ["x" * 65],
            "turns": ["Hi"],
            "expected": {"tools": []},
        })

    # Database summary derivation for legacy and subset rows
    now_dt = datetime.now(UTC)
    legacy_row = RunRow(
        id="run-legacy",
        owner="owner-1",
        status="completed",
        created_at=now_dt,
        completed_at=now_dt,
        lease_until=now_dt,
        options={"version": "v1", "agent": "demo", "min_pass_rate": 0.85},
        dataset_sha256="0" * 64,
        total_cases=1,
        finished_cases=1,
    )
    legacy_summary = db_summary(legacy_row)
    assert legacy_summary.dataset is None
    assert legacy_summary.is_subset is False

    subset_row = RunRow(
        id="run-subset",
        owner="owner-1",
        status="completed",
        created_at=now_dt,
        completed_at=now_dt,
        lease_until=now_dt,
        options={
            "version": "v2",
            "agent": "demo",
            "min_pass_rate": 0.9,
            "dataset": "smoke_cases",
            "tags": ["smoke"],
        },
        dataset_sha256="1" * 64,
        total_cases=1,
        finished_cases=1,
    )
    subset_summary = db_summary(subset_row)
    assert subset_summary.dataset == "smoke_cases"
    assert subset_summary.is_subset is True


def test_read_dataset_display_name_hides_parent_path(tmp_path):
    bad_file = tmp_path / "bad.jsonl"
    bad_file.write_text("\n", encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        read_dataset(bad_file, display_name="bad.jsonl")
    message = str(exc_info.value)
    assert message.startswith("bad.jsonl:")
    assert str(tmp_path) not in message
