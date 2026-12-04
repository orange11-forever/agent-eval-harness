"""Read and fingerprint the exact JSONL bytes used by a run."""
import hashlib
import sysconfig
from pathlib import Path

from pydantic import ValidationError

from backend.app.models.trace import GoldenCase

DEFAULT_DATASET = Path(__file__).resolve().parents[3] / "datasets" / "golden_cases.jsonl"
if not DEFAULT_DATASET.is_file():
    DEFAULT_DATASET = Path(sysconfig.get_path("data")) / "share" / "agent-eval-harness" / "golden_cases.jsonl"


def read_dataset(path: str | Path = DEFAULT_DATASET) -> tuple[list[GoldenCase], str]:
    path = Path(path)
    data = path.read_bytes()
    cases: list[GoldenCase] = []
    ids: set[str] = set()
    for number, line in enumerate(data.decode("utf-8-sig").splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = GoldenCase.model_validate_json(line)
        except ValidationError as exc:
            issue = exc.errors(include_input=False)[0]
            raise ValueError(f"{path}:{number}: {issue['loc']}: {issue['msg']}") from exc
        if case.id in ids:
            raise ValueError(f"{path}:{number}: duplicate case ID {case.id}")
        ids.add(case.id)
        cases.append(case)
    if not cases:
        raise ValueError(f"{path}: dataset is empty")
    return cases, hashlib.sha256(data).hexdigest()
