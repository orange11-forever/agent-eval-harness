"""Controlled dataset catalog, manifest loader, and security boundary helpers."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import Field, ValidationError, field_validator

from backend.app.core.dataset import (
    case_preview,
    filter_cases,
    read_dataset,
    resolve_default_datasets_dir,
    subset_digest,
)
from backend.app.models.trace import (
    Contract,
    DATASET_ID_PATTERN,
    DatasetDetail,
    DatasetSummary,
    GoldenCase,
    Persona,
)

_DATASET_ID_RE = re.compile(DATASET_ID_PATTERN.removesuffix("$") + r"\Z")


class DatasetConfigError(ValueError):
    """Raised when the datasets directory, manifest, or single-file config is invalid."""


class DatasetNotFoundError(ValueError):
    """Raised when a requested dataset ID does not exist in the catalog."""


class DatasetValidationError(ValueError):
    """Raised when a discovered dataset file fails JSONL or schema validation."""


class DatasetMeta(Contract):
    """Optional operator-supplied display metadata for one dataset in datasets.json."""

    title: str | None = None
    description: str = ""


class DatasetsManifest(Contract):
    """Validated schema for optional operator-managed datasets.json manifest."""

    version: Literal[1] = 1
    default: str | None = None
    datasets: dict[str, DatasetMeta] = Field(default_factory=dict)

    @field_validator("default")
    @classmethod
    def validate_default_id(cls, value: str | None) -> str | None:
        if value is not None and not _DATASET_ID_RE.fullmatch(value):
            raise ValueError(f"Invalid default dataset id '{value}'.")
        return value

    @field_validator("datasets")
    @classmethod
    def validate_dataset_ids(cls, value: dict[str, DatasetMeta]) -> dict[str, DatasetMeta]:
        for dataset_id in value:
            if not _DATASET_ID_RE.fullmatch(dataset_id):
                raise ValueError(f"Invalid dataset id '{dataset_id}'.")
        return value


def _is_within_dir(path: Path, root: Path) -> bool:
    """Return True only when path resolves strictly inside root."""
    try:
        resolved_root = root.resolve()
        resolved_path = path.resolve()
    except OSError:
        return False
    return resolved_path != resolved_root and resolved_path.is_relative_to(resolved_root)


def _nonfinite(_: str) -> None:
    raise ValueError("Nonfinite JSON number.")


def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, val in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key '{key}'.")
        result[key] = val
    return result


def _format_validation_error(exc: ValidationError) -> str:
    parts: list[str] = []
    for err in exc.errors(include_url=False, include_context=False):
        loc = ".".join(str(item) for item in err.get("loc", ()))
        msg = err.get("msg", "Invalid value")
        parts.append(f"{loc}: {msg}" if loc else msg)
    return "; ".join(parts) or "Validation failed."


def _sanitize_dataset_error(path: Path, exc: Exception) -> str:
    if isinstance(exc, UnicodeDecodeError):
        return f"{path.name}: invalid UTF-8 encoding ({exc.reason})"
    if isinstance(exc, OSError):
        return f"{path.name}: {exc.strerror or type(exc).__name__}"
    message = str(exc)
    if message.startswith(f"{path.name}:"):
        return message
    return f"{path.name}: {message}"


@dataclass
class _CatalogEntry:
    dataset_id: str
    path: Path
    meta: DatasetMeta | None = None
    cases: list[GoldenCase] | None = None
    sha256: str | None = None
    error: str | None = None
    loaded: bool = False

    def ensure_loaded(self) -> None:
        if self.loaded:
            return
        self.loaded = True
        try:
            self.cases, self.sha256 = read_dataset(self.path, display_name=self.path.name)
        except (OSError, ValueError) as exc:
            self.error = _sanitize_dataset_error(self.path, exc)


class DatasetCatalog:
    """Controlled dataset catalog exposing validated IDs, summaries, details, and subsets."""

    def __init__(self, entries: dict[str, _CatalogEntry], default_id: str) -> None:
        self._entries = entries
        self.default_id = default_id

    def _require_entry(self, dataset_id: str) -> _CatalogEntry:
        if not isinstance(dataset_id, str) or not _DATASET_ID_RE.fullmatch(dataset_id):
            raise DatasetNotFoundError(f"Dataset '{dataset_id}' was not found.")
        entry = self._entries.get(dataset_id)
        if entry is None:
            raise DatasetNotFoundError(f"Dataset '{dataset_id}' was not found.")
        return entry

    def _summary_for(self, entry: _CatalogEntry) -> DatasetSummary:
        entry.ensure_loaded()
        title = (entry.meta.title.strip() if entry.meta and entry.meta.title else "") or entry.dataset_id
        description = entry.meta.description if entry.meta else ""
        is_default = entry.dataset_id == self.default_id
        if entry.error is not None or entry.cases is None:
            return DatasetSummary(
                id=entry.dataset_id,
                title=title,
                description=description,
                is_default=is_default,
                valid=False,
                error=entry.error,
            )
        return DatasetSummary(
            id=entry.dataset_id,
            title=title,
            description=description,
            is_default=is_default,
            valid=True,
            case_count=len(entry.cases),
            categories=sorted({case.category for case in entry.cases}),
            tags=sorted({tag for case in entry.cases for tag in case.tags}),
            personas=sorted({case.persona for case in entry.cases}),
            sha256=entry.sha256,
        )

    def list_summaries(self) -> list[DatasetSummary]:
        """Return dataset summaries with the default dataset first, then sorted by ID."""
        ordered = sorted(
            self._entries.values(),
            key=lambda entry: (entry.dataset_id != self.default_id, entry.dataset_id),
        )
        return [self._summary_for(entry) for entry in ordered]

    def get_detail(self, dataset_id: str) -> DatasetDetail:
        """Return full preview detail for one validated dataset ID."""
        entry = self._require_entry(dataset_id)
        summary = self._summary_for(entry)
        if not summary.valid or entry.cases is None:
            raise DatasetValidationError(summary.error or f"{entry.path.name}: invalid dataset")
        return DatasetDetail(
            **summary.model_dump(),
            cases=[case_preview(case) for case in entry.cases],
        )

    def load_cases(
        self,
        dataset_id: str | None = None,
        *,
        categories: Sequence[str] = (),
        tags: Sequence[str] = (),
        personas: Sequence[Persona] = (),
        case_ids: Sequence[str] = (),
    ) -> tuple[str, list[GoldenCase], str]:
        """Load and optionally filter cases from the target or default dataset."""
        target_id = self.default_id if dataset_id is None else dataset_id
        entry = self._require_entry(target_id)
        entry.ensure_loaded()
        if entry.error is not None or entry.cases is None or entry.sha256 is None:
            raise DatasetValidationError(entry.error or f"{entry.path.name}: invalid dataset")
        if categories or tags or personas or case_ids:
            selected = filter_cases(
                entry.cases,
                categories=categories,
                tags=tags,
                personas=personas,
                case_ids=case_ids,
            )
        else:
            selected = list(entry.cases)
        digest = subset_digest(entry.cases, selected, entry.sha256)
        return target_id, selected, digest


def _load_manifest(root: Path) -> DatasetsManifest:
    manifest_path = root / "datasets.json"
    if not manifest_path.is_symlink() and not manifest_path.exists():
        return DatasetsManifest()
    if not _is_within_dir(manifest_path, root):
        raise DatasetConfigError("Dataset manifest 'datasets.json' escapes the datasets directory.")
    if not manifest_path.is_file():
        raise DatasetConfigError("Dataset manifest 'datasets.json' is not a regular file.")
    try:
        raw_text = manifest_path.read_text(encoding="utf-8-sig")
        decoded = json.loads(
            raw_text,
            parse_constant=_nonfinite,
            object_pairs_hook=_reject_duplicate_keys,
        )
        return DatasetsManifest.model_validate(decoded)
    except ValidationError as exc:
        raise DatasetConfigError(
            f"Invalid dataset manifest 'datasets.json': {_format_validation_error(exc)}"
        ) from exc
    except json.JSONDecodeError as exc:
        raise DatasetConfigError(
            f"Malformed JSON in dataset manifest 'datasets.json': {exc.msg} (line {exc.lineno})."
        ) from exc
    except UnicodeDecodeError as exc:
        raise DatasetConfigError(
            f"Could not decode dataset manifest 'datasets.json': invalid UTF-8 ({exc.reason})."
        ) from exc
    except OSError as exc:
        raise DatasetConfigError(
            f"Could not load dataset manifest 'datasets.json': {exc.strerror or type(exc).__name__}."
        ) from exc
    except (ValueError, TypeError, RecursionError) as exc:
        raise DatasetConfigError(f"Could not load dataset manifest 'datasets.json': {exc}") from exc


def _pick_default_id(entries: dict[str, _CatalogEntry]) -> str:
    ordered_ids = sorted(entries)
    for dataset_id in ordered_ids:
        entry = entries[dataset_id]
        entry.ensure_loaded()
        if entry.error is None:
            return dataset_id
    return ordered_ids[0]


def _load_directory_catalog(dir_path: Path) -> DatasetCatalog:
    if not dir_path.exists() or not dir_path.is_dir():
        raise DatasetConfigError("Configured datasets directory does not exist or is not a directory.")
    try:
        root = dir_path.resolve()
    except OSError as exc:
        raise DatasetConfigError("Could not resolve datasets directory.") from exc

    manifest = _load_manifest(root)

    try:
        children = sorted(root.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        raise DatasetConfigError("Could not list datasets directory.") from exc

    discovered: dict[str, Path] = {}
    for child in children:
        if child.name.startswith(".") or child.suffix != ".jsonl":
            continue
        dataset_id = child.stem
        if not _DATASET_ID_RE.fullmatch(dataset_id):
            continue
        if not _is_within_dir(child, root):
            continue
        if not child.is_file():
            continue
        discovered[dataset_id] = child

    if not discovered:
        raise DatasetConfigError("No valid dataset files were found in the datasets directory.")

    missing_keys = [key for key in manifest.datasets if key not in discovered]
    if missing_keys:
        raise DatasetConfigError(
            f"Manifest references missing dataset(s): {', '.join(missing_keys)}."
        )
    if manifest.default is not None and manifest.default not in discovered:
        raise DatasetConfigError(
            f"Manifest default dataset '{manifest.default}' does not exist."
        )

    entries = {
        dataset_id: _CatalogEntry(
            dataset_id=dataset_id,
            path=path,
            meta=manifest.datasets.get(dataset_id),
        )
        for dataset_id, path in sorted(discovered.items())
    }
    if manifest.default is not None:
        default_id = manifest.default
    elif "golden_cases" in entries:
        default_id = "golden_cases"
    else:
        default_id = _pick_default_id(entries)

    return DatasetCatalog(entries=entries, default_id=default_id)


def _load_single_file_catalog(file_path: Path) -> DatasetCatalog:
    if not file_path.is_file():
        raise DatasetConfigError(f"Configured dataset file '{file_path.name}' was not found.")
    try:
        cases, digest = read_dataset(file_path, display_name=file_path.name)
    except (OSError, ValueError) as exc:
        raise DatasetConfigError(_sanitize_dataset_error(file_path, exc)) from exc

    stem = file_path.stem
    dataset_id = stem if _DATASET_ID_RE.fullmatch(stem) else "default"
    entry = _CatalogEntry(
        dataset_id=dataset_id,
        path=file_path,
        cases=cases,
        sha256=digest,
        loaded=True,
    )
    return DatasetCatalog(entries={dataset_id: entry}, default_id=dataset_id)


def _clean_path_arg(value: str | Path | None) -> str:
    return str(value).strip() if value is not None else ""


def load_dataset_catalog(
    *,
    datasets_dir: str | Path | None = None,
    explicit_file: str | Path | None = None,
    default_path: str | Path | None = None,
) -> DatasetCatalog:
    """Load the active dataset catalog using directory, single-file, or default precedence."""
    explicit_dir = _clean_path_arg(datasets_dir)
    if explicit_dir:
        return _load_directory_catalog(Path(explicit_dir))

    explicit_file_spec = _clean_path_arg(explicit_file)
    if explicit_file_spec:
        return _load_single_file_catalog(Path(explicit_file_spec))

    env_dir = os.getenv("HARNESS_DATASETS_DIR", "").strip()
    if env_dir:
        return _load_directory_catalog(Path(env_dir))

    file_spec = _clean_path_arg(default_path) or os.getenv("HARNESS_DATASET", "").strip()
    if file_spec:
        return _load_single_file_catalog(Path(file_spec))

    return _load_directory_catalog(resolve_default_datasets_dir())
