# Multi-Dataset Management & Subset Runs Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Enable operator-managed multi-dataset discovery (`HARNESS_DATASETS_DIR` + optional `datasets.json`), deterministic subset filtering (`categories`, `tags`, `personas`, `case_ids`), API/pytest integration, and a read-only React Datasets browser with drawer filtering—all with zero database migrations and zero new dependencies.

**Architecture:** Extend `backend/app/models/trace.py` and `backend/app/db/database.py` with optional dataset/filter fields derived from `RunRow.options` JSON. Add pure filtering/fingerprinting helpers in `backend/app/core/dataset.py` and a hot-reloading, path-safe `DatasetCatalog` in `backend/app/core/dataset_catalog.py`. Wire `GET /api/datasets`, `GET /api/datasets/{id}`, and subset resolution into `backend/app/main.py` and `plugins/pytest_harness.py`, then surface dataset browsing and subset selection across `frontend/src/`.

**Tech Stack:** Python 3.11+, FastAPI, Pydantic v2 (`extra="forbid"`), SQLAlchemy 2.0 Async, pytest, React 18, TypeScript 5.9, Vite 7, Lucide React.

**Spec:** [2026-12-08-multi-dataset-subset-runs-design.md](file:///E:/agent-eval-harness/docs/superpowers/specs/2026-12-08-multi-dataset-subset-runs-design.md)

## Global Constraints

- Zero new Python or npm dependencies; zero database schema migrations.
- `datasets/golden_cases.jsonl` bytes MUST remain untouched; `from backend.app.core.dataset import DEFAULT_DATASET, read_dataset` and all existing `/api/*` and `pytest` flags remain 100% backward compatible.
- Security boundary: API endpoints only accept validated `DATASET_ID_PATTERN` IDs looked up in the operator catalog—never arbitrary filesystem paths; out-of-bounds `.jsonl` symlinks are skipped silently (`404`/`422`), out-of-bounds `datasets.json` symlinks fail with `503`; error messages never leak absolute host paths.
- Subset filter semantics: AND across axes (`categories`, `tags`, `personas`, `case_ids`), OR within an axis, original order preserved; unknown `case_ids` or 0 matches raise `ValueError` (`422` API / exit code `4` pytest).
- Fingerprint semantics: unfiltered or full-set selection returns raw JSONL file SHA-256; true subsets return `sha256(b"subset:v1\n" + file_sha256.encode("ascii") + b"\n" + "\n".join(c.id for c in selected).encode("utf-8")).hexdigest()`.
- Windows test note: pass `--basetemp=artifacts/pytest-tmp` to pytest; sandboxed `asyncio` pytest hangs on Windows (set `NotificationTimeoutSeconds: 15`, kill if hung, retry with `BypassSandbox: true`).

## Review Focus

1. **Path traversal & out-of-bounds symlinks** — `dataset="../evil"`, `GET /api/datasets/..%2Fsecret`, out-of-bounds `.jsonl` symlink skipped (`404`/`422`), out-of-bounds `datasets.json` symlink fails with `503`. *(Pinned in Tasks 2, 3)*
2. **Per-file JSONL corruption isolation without absolute path leakage** — One broken `.jsonl` inside a valid `datasets_dir` still returns `200` on `GET /api/datasets` (`valid=False`, `error` shows filename + line only), while `GET /api/datasets/{bad}` and `POST /api/runs` on it return `422`. *(Pinned in Tasks 2, 3)*
3. **Full vs. subset fingerprint & empty/unknown filter rejection** — Full selection preserves raw-bytes SHA-256; true subset yields deterministic `subset:v1` SHA-256; unknown `case_id` or 0 matches returns `422` / pytest exit code `4`. *(Pinned in Tasks 1, 3, 4)*
4. **Legacy DB rows & single-file `HARNESS_DATASET` backward compatibility** — Pre-existing DB rows lacking `dataset`/filter keys in `options` deserialize cleanly (`dataset=None`, `is_subset=False`); explicit `dataset_path`/`HARNESS_DATASET` exposes only that file without scanning sibling files. *(Pinned in Tasks 1, 2, 3)*
5. **CLI precedence & `-k` gate enforcement on filtered subsets** — `--eval-datasets-dir` > `HARNESS_DATASETS_DIR` > `HARNESS_DATASET` > default dir when `--eval-dataset` is omitted; explicit file-path `--eval-dataset=<path>` wins over `--eval-datasets-dir`; `-k` omitting cases from the filtered subset still triggers `missing_case_ids` gate failure. *(Pinned in Task 4)*

---

## File Structure

- Modify: `backend/app/models/trace.py` — `DATASET_ID_PATTERN`, `Persona`, `GoldenCase.tags`, `RunOptions` dataset & filter fields, `RunSummary.{dataset, is_subset}`, `DatasetCasePreview`, `DatasetSummary`, `DatasetDetail`.
- Modify: `backend/app/db/database.py` — derive `dataset` & `is_subset` in `summary(row)`.
- Modify: `backend/app/core/dataset.py` — `DEFAULT_DATASETS_DIR` discovery helper, `filter_cases`, `subset_digest`, `case_preview`, sanitized filename-only error formatting option.
- Create: `backend/app/core/dataset_catalog.py` — `DatasetConfigError`, `DatasetNotFoundError`, `DatasetValidationError`, `DatasetMeta`, `DatasetsManifest`, `DatasetCatalog`, `load_dataset_catalog`.
- Create: `datasets/smoke_cases.jsonl`, `datasets/datasets.json`; Modify: `pyproject.toml`.
- Modify: `backend/app/main.py`, `docker-compose.yml` — `datasets_dir`, `GET /api/datasets`, `GET /api/datasets/{dataset_id}`, `POST /api/runs` catalog + subset resolution.
- Modify: `plugins/pytest_harness.py` — `--eval-datasets-dir`, dual-mode `--eval-dataset`, `--eval-category`/`--eval-tag`/`--eval-persona`/`--eval-case-id`, cached resolved target factory on `Gate`.
- Modify: `frontend/src/api.ts`, `frontend/src/main.tsx`, `frontend/src/styles.css`; Create: `frontend/src/pages/Datasets.tsx`.
- Modify: `frontend/src/ui.tsx`, `frontend/src/pages/Runs.tsx`, `frontend/src/pages/Comparison.tsx`, `README.md`.
- Tests: `tests/test_dataset.py`, `tests/test_dataset_catalog.py`, `tests/test_datasets_api.py`, `tests/test_pytest_gate.py`.

---

### Task 1: Shared Contracts, Subset Filtering & Database Summary Derivation

**Files:**
- Modify: `backend/app/models/trace.py:16-195`
- Modify: `backend/app/db/database.py:61-70`
- Modify: `backend/app/core/dataset.py:1-34`
- Test: `tests/test_dataset.py`

**Interfaces:**
- Consumes: `Contract`, `GoldenCase`, `RunOptions`, `RunSummary` in `backend.app.models.trace`.
- Produces:
  - `backend.app.models.trace`:
    - `DATASET_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"`
    - `Persona = Literal["normal", "ambiguous", "boundary"]`
    - `GoldenCase.tags: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(default_factory=list)` (strips whitespace, rejects blank items, deduplicates preserving order).
    - `RunOptions`: adds optional `dataset: str | None = Field(default=None, pattern=DATASET_ID_PATTERN)`, `categories: list[str] = Field(default_factory=list)`, `tags: list[str] = Field(default_factory=list)`, `personas: list[Persona] = Field(default_factory=list)`, `case_ids: list[str] = Field(default_factory=list)` (each list validator strips items, rejects blank strings, deduplicates preserving order) + helper `has_subset_filters() -> bool`.
    - `RunSummary`: adds `dataset: str | None = None`, `is_subset: bool = False`.
    - `DatasetCasePreview(Contract)`: `(id: str, title: str, category: str, persona: Persona, tags: list[str], turns: list[str], expected_tools: list[str], has_output_schema: bool, has_answer_pattern: bool, per_turn_count: int, rubric_keys: list[str], reference: str)`.
    - `DatasetSummary(Contract)`: `(id: str, title: str, description: str = "", is_default: bool = False, valid: bool = True, error: str | None = None, case_count: int = 0, categories: list[str] = Field(default_factory=list), tags: list[str] = Field(default_factory=list), personas: list[Persona] = Field(default_factory=list), sha256: str | None = None)`.
    - `DatasetDetail(DatasetSummary)`: adds `cases: list[DatasetCasePreview] = Field(default_factory=list)`.
  - `backend.app.core.dataset`:
    - `filter_cases(cases: Sequence[GoldenCase], *, categories: Sequence[str] = (), tags: Sequence[str] = (), personas: Sequence[Persona] = (), case_ids: Sequence[str] = ()) -> list[GoldenCase]`
    - `subset_digest(all_cases: Sequence[GoldenCase], selected_cases: Sequence[GoldenCase], file_sha256: str) -> str`
    - `case_preview(case: GoldenCase) -> DatasetCasePreview`
    - Keep `DEFAULT_DATASET` and `read_dataset(path)` backward compatible; accept optional `display_name: str | None = None` on `read_dataset` so callers can format errors with filename only (no host paths).
  - `backend.app.db.database`: `summary(row)` sets `dataset=row.options.get("dataset")` and `is_subset=any(bool(row.options.get(k)) for k in ("categories", "tags", "personas", "case_ids"))`.

- [ ] **Step 1: Write failing tests in `tests/test_dataset.py`**

Add tests covering `GoldenCase.tags`, `RunOptions` filter normalization/validation, `filter_cases` (AND across axes, OR within axis, original order, unknown `case_ids`, empty match), `subset_digest` (full vs. true subset), `case_preview`, and legacy `RunRow` without `dataset`/filter keys in `database.summary(row)`:
```python
import hashlib
from datetime import UTC, datetime
from pydantic import ValidationError
from backend.app.core.dataset import case_preview, filter_cases, subset_digest
from backend.app.db.database import RunRow, summary as db_summary
from backend.app.models.trace import DatasetDetail, GoldenCase, RunOptions


def test_filter_cases_and_subset_digest_semantics():
    c1 = GoldenCase(id="a", title="A", category="kb", persona="normal", tags=["smoke", "vpn"], turns=["hi"], expected={"tools": []})
    c2 = GoldenCase(id="b", title="B", category="ticket", persona="ambiguous", tags=["smoke"], turns=["hi"], expected={"tools": []})
    c3 = GoldenCase(id="c", title="C", category="kb", persona="boundary", tags=["policy"], turns=["hi"], expected={"tools": []})
    all_cases = [c1, c2, c3]
    raw_sha = hashlib.sha256(b"raw").hexdigest()

    assert [c.id for c in filter_cases(all_cases, categories=["kb"], tags=["smoke", "policy"])] == ["a", "c"]
    assert [c.id for c in filter_cases(all_cases, personas=["ambiguous", "boundary"])] == ["b", "c"]
    assert [c.id for c in filter_cases(all_cases, case_ids=["c", "a"])] == ["a", "c"]
    assert subset_digest(all_cases, all_cases, raw_sha) == raw_sha
    sub = subset_digest(all_cases, [c1, c3], raw_sha)
    assert sub != raw_sha and sub == subset_digest(all_cases, [c1, c3], raw_sha)

    with pytest.raises(ValueError, match="Unknown case ID"):
        filter_cases(all_cases, case_ids=["missing"])
    with pytest.raises(ValueError, match="No cases matched"):
        filter_cases(all_cases, categories=["kb"], personas=["ambiguous"])

    preview = case_preview(c1)
    assert preview.id == "a" and preview.tags == ["smoke", "vpn"] and preview.expected_tools == []


def test_run_options_filters_and_legacy_db_summary():
    opts = RunOptions(dataset="smoke_cases", categories=[" kb ", "kb"], tags=["smoke"])
    assert opts.dataset == "smoke_cases" and opts.categories == ["kb"] and opts.has_subset_filters() is True
    with pytest.raises(ValidationError):
        RunOptions(dataset="../evil")
    with pytest.raises(ValidationError):
        RunOptions(tags=["   "])

    legacy_row = RunRow(
        id="r1", owner="o1", status="completed", created_at=datetime.now(UTC),
        completed_at=datetime.now(UTC), lease_until=datetime.now(UTC),
        options={"version": "v1", "agent": "demo", "min_pass_rate": 0.85},
        dataset_sha256="a" * 64, total_cases=6, finished_cases=6, metrics=None, error=None,
    )
    legacy_summary = db_summary(legacy_row)
    assert legacy_summary.dataset is None and legacy_summary.is_subset is False
```

- [ ] **Step 2: Run test to verify failure**
Run: `.\.venv\Scripts\python.exe -m pytest tests/test_dataset.py -v --basetemp=artifacts/pytest-tmp`
Expected: FAIL (`ImportError`).

- [ ] **Step 3: Implement contract, dataset helper, and database summary updates**
Implement exact signatures in `backend/app/models/trace.py`, `backend/app/core/dataset.py`, and `backend/app/db/database.py`. Note: `expected_tools` in `case_preview(case)` should list tool names from `case.expected.tools` if present, or if `case.expected.tools is None` collect ordered tool names across `case.expected.per_turn`.

- [ ] **Step 4: Run tests to verify pass**
Run: `.\.venv\Scripts\python.exe -m pytest tests/test_dataset.py tests/test_database.py tests/test_storage_api.py -v --basetemp=artifacts/pytest-tmp`
Expected: PASS (3/3 test files pass; PostgreSQL skipped if unset).

- [ ] **Step 5: Commit**
```powershell
git add backend/app/models/trace.py backend/app/core/dataset.py backend/app/db/database.py tests/test_dataset.py
git commit -m "Add dataset contracts, subset filtering, and fingerprint helpers"
```

---

### Task 2: Controlled Dataset Catalog, Manifest, Security & Sample Datasets

**Files:**
- Create: `backend/app/core/dataset_catalog.py`
- Modify: `backend/app/core/dataset.py` (add `resolve_default_datasets_dir()` and keep `DEFAULT_DATASET`)
- Create: `datasets/smoke_cases.jsonl`
- Create: `datasets/datasets.json`
- Modify: `pyproject.toml:27-29`
- Test: `tests/test_dataset_catalog.py`

**Interfaces:**
- Consumes: `Contract`, `DATASET_ID_PATTERN`, `DatasetCasePreview`, `DatasetDetail`, `DatasetSummary`, `GoldenCase`, `Persona` from `backend.app.models.trace`; `case_preview`, `filter_cases`, `read_dataset`, `subset_digest` from `backend.app.core.dataset`.
- Produces (`backend.app.core.dataset_catalog`):
  - `DatasetConfigError(ValueError)` — missing/non-dir `datasets_dir`, empty dir with 0 valid-named `.jsonl`, malformed/out-of-bounds `datasets.json`, dangling manifest keys/default, or missing/corrupt explicit single-file `HARNESS_DATASET`.
  - `DatasetNotFoundError(ValueError)` — unknown or invalid `dataset_id`.
  - `DatasetValidationError(ValueError)` — target `.jsonl` inside a valid directory fails JSONL/schema validation (sanitized error with filename + line only, never absolute paths).
  - `DatasetMeta(Contract)`: `(title: str | None = None, description: str = "")`.
  - `DatasetsManifest(Contract)`: `(version: Literal[1] = 1, default: str | None = None, datasets: dict[str, DatasetMeta] = Field(default_factory=dict))`.
  - `DatasetCatalog`:
    - `default_id: str`
    - `list_summaries() -> list[DatasetSummary]`
    - `get_detail(dataset_id: str) -> DatasetDetail`
    - `load_cases(dataset_id: str | None = None, *, categories=(), tags=(), personas=(), case_ids=()) -> tuple[str, list[GoldenCase], str]` (returns `(resolved_id, selected_cases, digest)`).
  - `load_dataset_catalog(*, datasets_dir: str | Path | None = None, default_path: str | Path | None = None) -> DatasetCatalog`.
  - Precedence inside `load_dataset_catalog`:
    1. Explicit `datasets_dir` arg or non-empty `HARNESS_DATASETS_DIR` -> directory mode.
    2. Else explicit `default_path` arg or non-empty `HARNESS_DATASET` -> single-file compatibility mode (only that file; raises `DatasetConfigError` if missing/corrupt).
    3. Else `resolve_default_datasets_dir()` (repo `datasets/` -> `Path.cwd() / "datasets"` -> wheel `share/agent-eval-harness`) -> directory mode.

- [ ] **Step 1: Write failing tests in `tests/test_dataset_catalog.py`**

Cover Review Focus #1, #2, #4 + bundled sample datasets:
- Default repo catalog discovers both `golden_cases` (default, 6 cases, untouched) and `smoke_cases` (3 cases with tags, passing 3/3 with `Runner(RunOptions(agent="demo"))`).
- Directory mode with `datasets.json` manifest (UTF-8 BOM supported), dangling manifest key -> `DatasetConfigError`, bad manifest JSON / duplicate keys -> `DatasetConfigError`, empty dir -> `DatasetConfigError`.
- Single-file `default_path` / `HARNESS_DATASET` mode exposes ONLY that file (ignores sibling bad `.jsonl` in same `tmp_path`!), and raises `DatasetConfigError` if missing/corrupt.
- Per-file JSONL corruption isolation: valid `ok.jsonl` + corrupt `bad.jsonl` in same `datasets_dir` -> `list_summaries()` returns both (`ok.valid=True`, `bad.valid=False`, `bad.error` starts with `"bad.jsonl:"` and contains NO parent path string); `get_detail("bad")` and `load_cases("bad")` raise `DatasetValidationError`.
- Security: invalid filename stem (e.g., `bad name!.jsonl`) skipped; out-of-bounds `.jsonl` symlink skipped (use `pytest.skip` if Windows lacks symlink privilege, or also test helper `_is_within_dir` directly so coverage is deterministic on Windows!); out-of-bounds `datasets.json` symlink raises `DatasetConfigError`; `get_detail("../escape")` raises `DatasetNotFoundError`.

- [ ] **Step 2: Run test to verify failure**
Run: `.\.venv\Scripts\python.exe -m pytest tests/test_dataset_catalog.py -v --basetemp=artifacts/pytest-tmp`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `backend/app/core/dataset_catalog.py`, `resolve_default_datasets_dir()`, sample datasets & `pyproject.toml`**

- Implement `resolve_default_datasets_dir()` in `backend/app/core/dataset.py` checking: (1) `Path(__file__).resolve().parents[3] / "datasets"`, (2) `Path.cwd() / "datasets"`, (3) `Path(sysconfig.get_path("data")) / "share" / "agent-eval-harness"`.
- Implement `backend/app/core/dataset_catalog.py` with strict duplicate-key & non-finite JSON parsing for `datasets.json`, `utf-8-sig`, containment check `path.resolve().is_relative_to(root.resolve())`, and filename-only error sanitization.
- Create `datasets/smoke_cases.jsonl` (3 tagged cases covering `knowledge-base` `["smoke", "vpn"]`, `ticket-lookup` `["smoke", "ticket"]`, `policy-boundary` `["smoke", "safety"]` matching `DemoAgent` output schema & tools, verified 3/3 passing with `DemoAgent`).
- Create `datasets/datasets.json` (`version: 1`, `default: "golden_cases"`, titles & descriptions for `golden_cases` and `smoke_cases`).
- Update `pyproject.toml` `data-files` to include `datasets/golden_cases.jsonl`, `datasets/smoke_cases.jsonl`, `datasets/datasets.json`.
- Confirm `git diff datasets/golden_cases.jsonl` is empty!

- [ ] **Step 4: Run tests to verify pass**
Run: `.\.venv\Scripts\python.exe -m pytest tests/test_dataset_catalog.py tests/test_dataset.py -v --basetemp=artifacts/pytest-tmp`
Expected: PASS.

- [ ] **Step 5: Commit**
```powershell
git add backend/app/core/dataset.py backend/app/core/dataset_catalog.py datasets/smoke_cases.jsonl datasets/datasets.json pyproject.toml tests/test_dataset_catalog.py
git commit -m "Add controlled dataset catalog, manifest loader, and smoke dataset"
```

---

### Task 3: FastAPI `/api/datasets`, `/api/datasets/{id}`, `/api/runs` Subset Resolution & `docker-compose.yml`

**Files:**
- Modify: `backend/app/main.py`
- Modify: `docker-compose.yml:20-30`
- Test: `tests/test_datasets_api.py`

**Interfaces:**
- Consumes: `DatasetConfigError`, `DatasetNotFoundError`, `DatasetValidationError`, `load_dataset_catalog` from `backend.app.core.dataset_catalog`; `DatasetDetail`, `DatasetSummary` from `backend.app.models.trace`.
- Produces:
  - `create_app(*, database_url=None, dataset_path=None, datasets_dir=None, targets_path=None) -> FastAPI`
  - `GET /api/datasets -> list[DatasetSummary]` (`503` on `DatasetConfigError`).
  - `GET /api/datasets/{dataset_id} -> DatasetDetail` (`404` on `DatasetNotFoundError`, `422` on `DatasetValidationError`, `503` on `DatasetConfigError`).
  - `POST /api/runs`: loads dataset & applies filters via `asyncio.to_thread`, saves resolved `dataset` ID onto `options` (`resolved_options = options.model_copy(update={"dataset": resolved_id})`), returns `503` on `DatasetConfigError`, `422` on `(DatasetNotFoundError, DatasetValidationError, ValueError)`.
  - `docker-compose.yml`: `HARNESS_DATASET: ${HARNESS_DATASET:-}` and `HARNESS_DATASETS_DIR: ${HARNESS_DATASETS_DIR:-}`.

- [ ] **Step 1: Write failing tests in `tests/test_datasets_api.py`**

Test all API endpoints + Review Focus #1, #2, #3, #4:
- `GET /api/datasets` lists multiple datasets in `tmp_path` (`datasets_dir`), hot-reloads a newly added `.jsonl` without restarting `TestClient`, isolates a corrupt `.jsonl` (`200` list with `valid=False` and no host path in `error`, `422` on detail/run), and returns `404` on unknown/traversal IDs (`..%2Fsecret`, `nonexistent`).
- `GET /api/datasets/{id}` returns full `DatasetDetail` with `cases` preview fields.
- `POST /api/runs` with `{"agent": "demo", "version": "smoke-v1", "dataset": "smoke", "tags": ["vpn"]}` returns `202`, completes with `total_cases == 1`, `dataset == "smoke"`, `is_subset == True`, `dataset_sha256` distinct from full `smoke` run; returns `422` for unknown `dataset`, unknown `case_id`, or 0-match filter; returns `503` when `datasets_dir` is missing or `datasets.json` is corrupt.
- Single-file compatibility: `create_app(database_url=..., dataset_path=single_file)` exposes only that file, and returns `503` if missing.

- [ ] **Step 2: Run tests to verify failure**
Run: `.\.venv\Scripts\python.exe -m pytest tests/test_datasets_api.py -v --basetemp=artifacts/pytest-tmp`
Expected: FAIL (`404` / unexpected keyword `datasets_dir`).

- [ ] **Step 3: Update `backend/app/main.py` and `docker-compose.yml`**
Keep `Jobs.__init__` backward compatible with existing positional callers (`Jobs(db, dataset, limit)` still works, with optional `datasets_dir: Path | str | None = None` and `targets_path: Path | str | None = None`). When `dataset_path` is passed to `create_app`, pass it as `default_path`; when `dataset_path is None` and `datasets_dir is None`, pass `None` to `load_dataset_catalog` so env vars (`HARNESS_DATASETS_DIR` / `HARNESS_DATASET`) and `DEFAULT_DATASETS_DIR` resolve dynamically on every request! Also annotate `factory` parameter on `Jobs.execute` as `AgentFactory`.

- [ ] **Step 4: Run backend test suite**
Run: `.\.venv\Scripts\python.exe -m pytest tests/test_datasets_api.py tests/test_storage_api.py tests/test_targets_api.py -v --basetemp=artifacts/pytest-tmp`
Expected: PASS.

- [ ] **Step 5: Commit**
```powershell
git add backend/app/main.py docker-compose.yml tests/test_datasets_api.py
git commit -m "Expose /api/datasets endpoints and subset resolution in POST /api/runs"
```

---

### Task 4: Pytest Plugin Multi-Dataset & Subset CLI Flags

**Files:**
- Modify: `plugins/pytest_harness.py`
- Test: `tests/test_pytest_gate.py`

**Interfaces:**
- Consumes: `DatasetConfigError`, `DatasetNotFoundError`, `DatasetValidationError`, `load_dataset_catalog` from `backend.app.core.dataset_catalog`; `filter_cases`, `read_dataset`, `subset_digest` from `backend.app.core.dataset`.
- Produces (`plugins/pytest_harness.py`):
  - CLI options:
    - `--eval-dataset` (default `None`, accepts file path or catalog dataset ID)
    - `--eval-datasets-dir` (default `None`, falls back to `HARNESS_DATASETS_DIR`)
    - `--eval-category` (`action="append"`, supports repeated flags or comma-separated values)
    - `--eval-tag` (`action="append"`, supports repeated flags or comma-separated values)
    - `--eval-persona` (`action="append"`, supports repeated flags or comma-separated values)
    - `--eval-case-id` (`action="append"`, supports repeated flags or comma-separated values)
  - Precedence in `get_gate(config)`:
    - Explicit `--eval-dataset=<val>`: if `<val>` contains `/` or `\`, ends with `.jsonl`, or `Path(<val>).is_file()` -> file mode (`read_dataset`); else catalog lookup via `load_dataset_catalog(datasets_dir=opt("--eval-datasets-dir"))`.
    - Omitted `--eval-dataset`: `load_dataset_catalog(datasets_dir=opt("--eval-datasets-dir"))` (which follows `--eval-datasets-dir` > `HARNESS_DATASETS_DIR` > `HARNESS_DATASET` > `DEFAULT_DATASETS_DIR`!).
  - Applies `filter_cases` & `subset_digest` inside `get_gate`, persists resolved `dataset` & filters on `gate.options`, caches resolved target `factory` on `Gate` (avoiding double resolution in `_harness_batch`), and converts all dataset/filter errors to `pytest.UsageError` (exit code `4`).

- [ ] **Step 1: Write failing tests in `tests/test_pytest_gate.py`**

Add `test_gate_multi_dataset_and_subset_filters(tmp_path)` covering Review Focus #3 and #5:
- Create `datasets_dir` with `smoke.jsonl` (3 tagged cases) and `other.jsonl` (1 case); run pytest subprocesses:
  1. `--eval-datasets-dir <dir> --eval-dataset=smoke --eval-tag=vpn --min-pass-rate=1.0 --eval-report <r1>`: exit `0`, report has `gate_passed: true`, `metrics.total_cases == 1`, `options.dataset == "smoke"`, `options.tags == ["vpn"]`.
  2. `--eval-datasets-dir <dir> --eval-dataset=smoke --eval-tag=smoke -k <only_one_id> --min-pass-rate=1.0`: exit `1` (blocked by `missing_case_ids` within the filtered subset!).
  3. `--eval-datasets-dir <dir> --eval-dataset=smoke --eval-case-id=does_not_exist --min-pass-rate=1.0`: exit `4` (`USAGE_ERROR`).
  4. Precedence check: `HARNESS_DATASET` pointing to a bad/other file + `--eval-datasets-dir <dir>` (omitting `--eval-dataset`): `--eval-datasets-dir` wins (exit `0`).
  5. File-path override: `--eval-datasets-dir <dir> --eval-dataset=<direct_file_path> --min-pass-rate=1.0`: file-path mode wins (exit `0`).

- [ ] **Step 2: Run tests to verify failure**
Run: `.\.venv\Scripts\python.exe -m pytest tests/test_pytest_gate.py -v --basetemp=artifacts/pytest-tmp`
Expected: FAIL (unrecognized CLI options).

- [ ] **Step 3: Update `plugins/pytest_harness.py`**
Implement helper `_split_values(raw: list[str] | None) -> list[str]` splitting comma-separated values and stripping whitespace, update `pytest_addoption`, `get_gate`, `pytest_configure` (trigger early validation when any `--eval-datasets-dir` or subset filter flag is passed unless `--collect-only`), and `_harness_batch` (reusing cached `gate.factory`).

- [ ] **Step 4: Run full backend test suite**
Run: `.\.venv\Scripts\python.exe -m pytest -q --basetemp=artifacts/pytest-tmp --min-pass-rate=0.85`
Expected: PASS (all existing + new tests pass, 1 skipped PostgreSQL, Agent gate PASS 6/6).

- [ ] **Step 5: Commit**
```powershell
git add plugins/pytest_harness.py tests/test_pytest_gate.py
git commit -m "Support dataset catalog IDs and subset filters in pytest harness"
```

---

### Task 5: Frontend Contracts, Read-Only `DatasetsPage` & Sidebar Navigation

**Files:**
- Modify: `frontend/src/api.ts`
- Create: `frontend/src/pages/Datasets.tsx`
- Modify: `frontend/src/main.tsx`
- Modify: `frontend/src/styles.css`

**Interfaces:**
- Consumes: `GET /api/datasets -> DatasetSummary[]` and `GET /api/datasets/{id} -> DatasetDetail` from Task 3.
- Produces:
  - `frontend/src/api.ts`:
    - `export type Persona = "normal" | "ambiguous" | "boundary";`
    - `export interface DatasetCasePreview { id: string; title: string; category: string; persona: Persona; tags: string[]; turns: string[]; expected_tools: string[]; has_output_schema: boolean; has_answer_pattern: boolean; per_turn_count: number; rubric_keys: string[]; reference: string; }`
    - `export interface DatasetSummary { id: string; title: string; description: string; is_default: boolean; valid: boolean; error: string | null; case_count: number; categories: string[]; tags: string[]; personas: Persona[]; sha256: string | null; }`
    - `export interface DatasetDetail extends DatasetSummary { cases: DatasetCasePreview[]; }`
    - `export interface RunPreset { dataset?: string; categories?: string[]; tags?: string[]; personas?: Persona[]; case_ids?: string[]; }`
    - Extend `RunSummary` (`dataset?: string | null; is_subset?: boolean;`), `RunOptions` & `RunForm` (optional `dataset?: string | null; categories?: string[]; tags?: string[]; personas?: Persona[]; case_ids?: string[];`).
    - Route helpers: `apiDataset(id: string)` and `datasetHref(id: string)`.
  - `frontend/src/pages/Datasets.tsx`: `DatasetsPage({ selectedId, onStartWithPreset }: { selectedId?: string; onStartWithPreset: (preset: RunPreset) => void })` — displays all datasets, shows valid/error state cleanly, lets users filter cases by keyword + category/tag/persona chips, expand case details (all turns, expected tools, schema/regex/rubric flags, reference), and click "用当前筛选新建评测（N 条）" to open `NewRunDrawer` pre-populated with the active dataset & filters.
  - `frontend/src/main.tsx`: adds `数据集` (`#/datasets`, `Database` icon) to `navigation`, routes `#/datasets` and `#/datasets/:id`, and holds `runPreset: RunPreset | undefined` passed to `NewRunDrawer` (accepting `initialPreset?: RunPreset` wired in Task 6, or add the optional prop stub cleanly on `NewRunDrawer` in Task 5/6 — note: keep `tsc --noEmit` green at the end of Task 5 by either adding `initialPreset?: RunPreset` prop to `NewRunDrawer` signature in Task 5 or passing it cleanly!).

- [ ] **Step 1: Update `frontend/src/api.ts`, create `frontend/src/pages/Datasets.tsx`, update `frontend/src/main.tsx` & `frontend/src/styles.css`**
- Add exact TypeScript types & helpers in `frontend/src/api.ts`.
- Create `frontend/src/pages/Datasets.tsx` adhering strictly to existing Zinc Light/Dark CSS tokens (`--surface`, `--border`, `--text`, `.panel`, `.seg`, `.tag`, `.search-box`, `Empty`, `ErrorPanel`, `Loading`).
- Update `frontend/src/main.tsx` to add `#/datasets` and `#/datasets/:id` routes, breadcrumbs, page title, and `openCreateWithPreset(preset?: RunPreset)` state.
- Add `initialPreset?: RunPreset` prop to `NewRunDrawer` signature in `frontend/src/ui.tsx` (or wire full drawer UI in Task 6 while keeping `npm run build` 0-error in Task 5).
- Add cohesive styles for `.datasets-layout`, `.dataset-list`, `.dataset-card`, `.facet-row`, `.chip`, and `.case-expand` in `frontend/src/styles.css`.

- [ ] **Step 2: Verify TypeScript & Vite build**
Run: `Set-Location frontend; npm run build`
Expected: `tsc --noEmit && vite build` exits `0` with zero errors.

- [ ] **Step 3: Commit**
```powershell
git add frontend/src/api.ts frontend/src/pages/Datasets.tsx frontend/src/main.tsx frontend/src/ui.tsx frontend/src/styles.css
git commit -m "Add read-only Datasets browser page and navigation route"
```

---

### Task 6: Frontend `NewRunDrawer` Dataset/Subset Picker, Run/Comparison Indicators & `README.md`

**Files:**
- Modify: `frontend/src/ui.tsx`
- Modify: `frontend/src/pages/Runs.tsx`
- Modify: `frontend/src/pages/Comparison.tsx`
- Modify: `frontend/src/styles.css`
- Modify: `README.md`

**Interfaces:**
- Consumes: `DatasetSummary`, `DatasetDetail`, `RunPreset`, `apiDataset`, `RunSummary.{dataset, is_subset}`, `RunOptions.{dataset, categories, tags, personas, case_ids}` from Task 5.
- Produces:
  - `NewRunDrawer({ onClose, onCreated, initialPreset })` in `frontend/src/ui.tsx`:
    - Loads `GET /api/datasets`, selects `initialPreset?.dataset` -> default dataset -> first dataset.
    - Loads `GET /api/datasets/{selectedDataset.id}` when `selectedDataset?.valid` is true.
    - Renders dataset selector (showing title, case count, invalid error hint) and collapsible "子集筛选" box (category chips, tag chips, persona chips, optional case ID checkboxes; auto-expanded if `initialPreset` carries filters).
    - Computes live matching count client-side using the exact same AND-across-axes / OR-within-axis rule and shows `"将运行 X / Y 条用例"`.
    - Disables submit button and blocks `submit()` if datasets failed to load, selected dataset is invalid, or `matchedCount === 0`.
    - Includes `dataset` and non-empty filter lists (`categories`, `tags`, `personas`, `case_ids`) in `POST /api/runs` payload.
  - `RunTable` (`ui.tsx`) & `RunPage` (`Runs.tsx`): display `dataset` ID and `子集` badge in run rows and show dataset + active filter summary in `RunPage` metadata panel.
  - `Comparison.tsx`: render a subtle warning banner when `baseline.dataset_sha256 !== candidate.dataset_sha256` ("两次运行的数据集或子集范围不同，指标对比仅供参考。").
  - `README.md`: document `GET /api/datasets`, `GET /api/datasets/{id}`, `HARNESS_DATASETS_DIR`, `datasets.json`, `smoke_cases.jsonl`, `tags`, and subset filter API/CLI flags.

- [ ] **Step 1: Update `frontend/src/ui.tsx`, `frontend/src/pages/Runs.tsx`, `frontend/src/pages/Comparison.tsx`, `frontend/src/styles.css`, and `README.md`**
- Implement dynamic dataset + subset picker in `NewRunDrawer`, resetting selected filter arrays cleanly when the user switches to a different dataset manually (while preserving `initialPreset` filters on initial open!).
- Surface `dataset` & `子集` badges in `RunTable` and `RunPage`, plus mismatch notice in `Comparison.tsx`.
- Update `README.md` API table, Golden Dataset / Multi-dataset section, pytest CLI examples, and Docker Compose env table.

- [ ] **Step 2: Run full end-to-end verification**
Run:
1. `.\.venv\Scripts\python.exe -m pytest -q --basetemp=artifacts/pytest-tmp --min-pass-rate=0.85` (with `BypassSandbox: true` on Windows)
2. `Set-Location frontend; npm run build`
3. Verify `git diff main -- datasets/golden_cases.jsonl` is empty, and clean up `artifacts/pytest-tmp`.
Expected: All backend tests pass (Agent gate PASS 6/6) and frontend build exits `0` with zero TypeScript or bundler errors.

- [ ] **Step 3: Commit**
```powershell
git add frontend/src/ui.tsx frontend/src/pages/Runs.tsx frontend/src/pages/Comparison.tsx frontend/src/styles.css README.md
git commit -m "Add dataset and subset controls to workbench drawer, run views, and docs"
```
