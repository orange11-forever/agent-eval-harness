import json

import pytest

from backend.app.core.dataset import read_dataset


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
