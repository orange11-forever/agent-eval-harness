"""Read, filter, preview, and fingerprint JSONL evaluation datasets."""
import hashlib
import sysconfig
from collections.abc import Sequence
from io import StringIO
from pathlib import Path

from pydantic import ValidationError

from backend.app.models.trace import DatasetCasePreview, GoldenCase, Persona

DEFAULT_DATASET = Path(__file__).resolve().parents[3] / "datasets" / "golden_cases.jsonl"
if not DEFAULT_DATASET.is_file():
    DEFAULT_DATASET = Path(sysconfig.get_path("data")) / "share" / "agent-eval-harness" / "golden_cases.jsonl"


def resolve_default_datasets_dir() -> Path:
    """Resolve the default datasets directory across repo checkouts, CWD mounts, and wheel installs."""
    resolved = Path(__file__).resolve()
    candidates: list[Path] = []
    if len(resolved.parents) > 3:
        candidates.append(resolved.parents[3] / "datasets")
    candidates.append(Path.cwd() / "datasets")
    data_dir = sysconfig.get_path("data")
    if data_dir:
        candidates.append(Path(data_dir) / "share" / "agent-eval-harness")
    for candidate in candidates:
        if candidate.is_dir() and (candidate / "golden_cases.jsonl").is_file():
            return candidate
    if data_dir:
        wheel_dir = Path(data_dir) / "share" / "agent-eval-harness"
        if wheel_dir.is_dir():
            return wheel_dir
    return DEFAULT_DATASET.parent


def read_dataset(path: str | Path = DEFAULT_DATASET, *, display_name: str | None = None) -> tuple[list[GoldenCase], str]:
    path = Path(path)
    label = display_name or str(path)
    data = path.read_bytes()
    cases: list[GoldenCase] = []
    ids: set[str] = set()
    # JSON strings may contain Unicode line separators without ending a record.
    for number, line in enumerate(StringIO(data.decode("utf-8-sig"), newline=None), 1):
        if not line.strip(" \t\r\n"):
            continue
        try:
            case = GoldenCase.model_validate_json(line)
        except ValidationError as exc:
            issue = exc.errors(include_input=False)[0]
            raise ValueError(f"{label}:{number}: {issue['loc']}: {issue['msg']}") from exc
        if case.id in ids:
            raise ValueError(f"{label}:{number}: duplicate case ID {case.id}")
        ids.add(case.id)
        cases.append(case)
    if not cases:
        raise ValueError(f"{label}: dataset is empty")
    return cases, hashlib.sha256(data).hexdigest()


def filter_cases(
    cases: Sequence[GoldenCase],
    *,
    categories: Sequence[str] = (),
    tags: Sequence[str] = (),
    personas: Sequence[Persona] = (),
    case_ids: Sequence[str] = (),
) -> list[GoldenCase]:
    """Select cases matching all non-empty filter axes (OR within each axis), preserving dataset order."""
    known_ids = {case.id for case in cases}
    missing = list(dict.fromkeys(case_id for case_id in case_ids if case_id not in known_ids))
    if missing:
        raise ValueError(f"Unknown case ID(s): {', '.join(missing)}")

    category_set = set(categories)
    tag_set = set(tags)
    persona_set = set(personas)
    id_set = set(case_ids)

    selected = [
        case
        for case in cases
        if (not category_set or case.category in category_set)
        and (not tag_set or bool(tag_set.intersection(case.tags)))
        and (not persona_set or case.persona in persona_set)
        and (not id_set or case.id in id_set)
    ]
    if not selected:
        raise ValueError("No cases matched the selected filters.")
    return selected


def subset_digest(
    all_cases: Sequence[GoldenCase],
    selected_cases: Sequence[GoldenCase],
    file_sha256: str,
) -> str:
    """Return raw file SHA-256 for full-dataset runs, or a deterministic subset fingerprint."""
    if len(selected_cases) == len(all_cases) and [c.id for c in selected_cases] == [c.id for c in all_cases]:
        return file_sha256
    payload = b"subset:v1\n" + file_sha256.encode("ascii") + b"\n" + "\n".join(c.id for c in selected_cases).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def case_preview(case: GoldenCase) -> DatasetCasePreview:
    """Build a lightweight UI/API preview for a golden case."""
    case_tools = None if case.expected.tools is None else [tool.name for tool in case.expected.tools]
    turn_tools = {
        turn.turn: [tool.name for tool in turn.tools]
        for turn in case.expected.per_turn
        if turn.tools is not None
    }
    expected_tools = (
        case_tools
        if case_tools is not None
        else [tool for tools in turn_tools.values() for tool in tools]
    )
    return DatasetCasePreview(
        id=case.id,
        title=case.title,
        category=case.category,
        persona=case.persona,
        tags=list(case.tags),
        turns=list(case.turns),
        expected_tools=expected_tools,
        expected_case_tools=case_tools,
        expected_turn_tools=turn_tools,
        has_output_schema=(
            case.expected.output_schema is not None
            or any(turn.output_schema is not None for turn in case.expected.per_turn)
        ),
        has_answer_pattern=(
            case.expected.answer_pattern is not None
            or any(turn.answer_pattern is not None for turn in case.expected.per_turn)
        ),
        per_turn_count=len(case.expected.per_turn),
        rubric_keys=list(case.rubric.keys()),
        reference=case.expected.reference,
    )
