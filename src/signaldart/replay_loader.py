"""Secure, cutoff-aware loader for immutable SignalDART Replay cases.

Only this ingestion boundary sees raw OpenDART ``rcept_no`` keys. Core JSON is
parsed from the exact in-memory bytes that passed its checksum. Immutable
financial-row/document files and pre-seeded cache records are retained on the
canonical bundle as checksum-bound bytes; their case-local paths are provenance
only and must never be reopened by consumers. Mutable runtime cache state
belongs outside that read-only fixture boundary. Stage visibility is exact for
target disclosures/CB snapshots, and human-authored ``expected.yaml`` bytes are
never opened.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import Any, Mapping, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import ValidationError

from .disclosure_pipeline import (
    NormalizationError,
    build_cb_snapshot,
    build_disclosure_summary,
    parse_date,
)
from .financial_pipeline import (
    FinancialNormalizationError,
    build_financial_report_candidate,
)
from .document_ai import document_cache_key
from .schemas import (
    AnalysisScope,
    CBEvent,
    CBSubmissionSnapshot,
    DisclosureSummary,
    EventRegistry,
    FinancialReportCandidate,
    ManifestFile,
    ReplayBundle,
    ReplayManifest,
    ReplayRuntimeArtifact,
    ReplayStage,
)


_REQUIRED_RUNTIME_FILES = frozenset(
    {
        "disclosures.json",
        "cb_snapshots.json",
        "financials.json",
        "history_events.json",
    }
)
_ARTIFACT_ROOTS = ("financial_rows", "documents", "ai_cache")
_AI_CACHE_NAMESPACES = frozenset({"document_ai", "solar"})
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CASE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_DOCUMENT_SCHEMA_VERSION = "1.0"
_DOCUMENT_ADAPTER_VERSION = "upstage-document-parse-v2"


class ReplayCaseError(ValueError):
    """A Replay case cannot be safely promoted to canonical runtime input."""


class FixtureIntegrityError(ReplayCaseError):
    """A declared runtime file is missing, unsafe, or has changed bytes."""


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects ambiguous duplicate mapping keys."""


def _construct_unique_mapping(
    loader: _UniqueKeySafeLoader,
    node: yaml.MappingNode,
    deep: bool = False,
) -> dict[Any, Any]:
    loader.flatten_mapping(node)
    result: dict[Any, Any] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in result
        except TypeError as error:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "found an unhashable mapping key",
                key_node.start_mark,
            ) from error
        if duplicate:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key: {key!r}",
                key_node.start_mark,
            )
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_UniqueKeySafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_unique_mapping,
)


@dataclass(frozen=True)
class RawReplayPayloads:
    """Verified raw payloads kept private to the ingestion boundary."""

    disclosures: tuple[dict[str, Any], ...]
    cb_snapshots: tuple[dict[str, Any], ...]
    financials: tuple[dict[str, Any], ...]
    history_events: tuple[dict[str, Any], ...]


@dataclass(frozen=True, slots=True)
class VerifiedReplayFile:
    """Public path-free bytes retained from one verified manifest entry."""

    relative_path: str
    sha256: str
    data: bytes


@dataclass(frozen=True, slots=True)
class _VerifiedRuntimeFile:
    """One case-local path and the immutable bytes that passed its checksum."""

    path: Path
    sha256: str
    data: bytes


def load_replay_case(cases_root: Path, case_id: str, stage_name: str) -> ReplayBundle:
    """Load one verified Replay stage without consulting golden expectations."""
    case_dir = _resolve_case_directory(cases_root, case_id)
    manifest = _load_manifest(case_dir)
    if manifest.case_id != case_id:
        raise ReplayCaseError("manifest case_id does not match requested case_id")
    _validate_manifest_timezone(manifest)
    stage = next(
        (candidate for candidate in manifest.stages if candidate.name == stage_name),
        None,
    )
    if stage is None:
        raise ReplayCaseError(f"unknown stage: {stage_name}")

    verified_files = _read_verified_manifest_files(case_dir, manifest.files)
    payloads = _load_raw_case_files(verified_files)
    _validate_declared_replay_inputs(payloads, manifest, verified_files)
    _validate_runtime_artifact_closure(
        case_dir,
        verified_files,
        payloads.financials,
    )
    disclosures, snapshots = _normalize_visible_submissions(
        payloads,
        stage,
        manifest,
    )
    financial_candidates = _normalize_stage_financials(payloads.financials, stage)
    history_events = _normalize_history_events(payloads.history_events)

    try:
        documents_dir = _resolve_case_local_directory(case_dir, "documents")
        ai_cache_dir = _resolve_case_local_directory(case_dir, "ai_cache")
        runtime_artifacts = _build_runtime_artifacts(verified_files)
        return ReplayBundle(
            case_id=case_id,
            scope=manifest.scope,
            manifest=manifest,
            stage=stage,
            disclosures=disclosures,
            cb_records=snapshots,
            financial_candidates=financial_candidates,
            history_events=history_events,
            documents_dir=str(documents_dir),
            ai_cache_dir=str(ai_cache_dir),
            runtime_artifacts=runtime_artifacts,
        )
    except ValidationError as error:
        raise ReplayCaseError(f"invalid Replay bundle: {error}") from error


def verify_manifest_checksums(
    case_dir: Path, files: Sequence[ManifestFile]
) -> Mapping[str, VerifiedReplayFile]:
    """Return immutable checksum-bound bytes without exposing reopenable paths."""
    verified_files = _read_verified_manifest_files(case_dir, files)
    return MappingProxyType(
        {
            name: VerifiedReplayFile(
                relative_path=name,
                sha256=verified.sha256,
                data=verified.data,
            )
            for name, verified in verified_files.items()
        }
    )


def _read_verified_manifest_files(
    case_dir: Path,
    files: Sequence[ManifestFile],
) -> dict[str, _VerifiedRuntimeFile]:
    """Read each declared file once and retain only checksum-verified bytes."""
    if not files:
        raise FixtureIntegrityError("manifest has no runtime files")

    expected_identity = _expected_file_identity(case_dir)
    verified: dict[str, _VerifiedRuntimeFile] = {}
    for item in files:
        relative = _validate_manifest_path(item.path)
        canonical_name = relative.as_posix()
        if canonical_name in verified:
            raise FixtureIntegrityError(f"duplicate manifest path: {canonical_name}")
        _require_supported_runtime_path(relative)
        if _SHA256.fullmatch(item.sha256) is None:
            raise FixtureIntegrityError(
                f"invalid lowercase sha256 for manifest path: {canonical_name}"
            )
        target, data = _read_case_file(
            case_dir,
            relative,
            expected_identity=expected_identity,
        )
        digest = hashlib.sha256(data).hexdigest()
        if digest != item.sha256:
            raise FixtureIntegrityError(
                f"checksum mismatch for manifest path: {canonical_name}"
            )
        verified[canonical_name] = _VerifiedRuntimeFile(
            path=target,
            sha256=digest,
            data=data,
        )

    missing = sorted(_REQUIRED_RUNTIME_FILES.difference(verified))
    if missing:
        raise FixtureIntegrityError(
            "manifest is missing required runtime files: " + ", ".join(missing)
        )
    return verified


def _expected_file_identity(case_dir: Path) -> tuple[int, int] | None:
    """Inspect golden metadata without ever opening or reading golden bytes."""
    expected = case_dir / "expected.yaml"
    try:
        metadata = expected.stat()
    except FileNotFoundError:
        return None
    except OSError as error:
        raise FixtureIntegrityError(
            "could not inspect expected.yaml identity"
        ) from error
    if not stat.S_ISREG(metadata.st_mode):
        raise FixtureIntegrityError("expected.yaml identity must be a regular file")
    return _stat_identity(metadata)


def _stat_identity(metadata: os.stat_result) -> tuple[int, int]:
    return metadata.st_dev, metadata.st_ino


def _read_case_file(
    case_dir: Path,
    relative: PurePosixPath,
    *,
    expected_identity: tuple[int, int] | None,
) -> tuple[Path, bytes]:
    """Open once, validate the opened identity, and read from that same handle."""
    canonical_name = relative.as_posix()
    target = _resolve_manifest_file(case_dir, relative)
    flags = os.O_RDONLY
    flags |= getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_CLOEXEC", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(target, flags)
    except OSError as error:
        raise FixtureIntegrityError(
            f"could not open manifest file: {canonical_name}"
        ) from error
    try:
        try:
            opened_metadata = os.fstat(descriptor)
        except OSError as error:
            raise FixtureIntegrityError(
                f"could not inspect opened manifest file: {canonical_name}"
            ) from error
        if not stat.S_ISREG(opened_metadata.st_mode):
            raise FixtureIntegrityError(
                f"manifest path is not a regular file: {canonical_name}"
            )
        opened_identity = _stat_identity(opened_metadata)
        if expected_identity is not None and opened_identity == expected_identity:
            raise FixtureIntegrityError(
                "golden expected.yaml alias cannot be a runtime file: " + canonical_name
            )
        if opened_metadata.st_nlink != 1:
            raise FixtureIntegrityError(
                f"runtime file cannot be a hard link: {canonical_name}"
            )
        try:
            path_metadata = target.stat(follow_symlinks=False)
        except OSError as error:
            raise FixtureIntegrityError(
                f"could not inspect manifest path after opening: {canonical_name}"
            ) from error
        if stat.S_ISLNK(path_metadata.st_mode):
            raise FixtureIntegrityError(
                f"manifest path cannot be a symlink: {canonical_name}"
            )
        if _stat_identity(path_metadata) != opened_identity:
            raise FixtureIntegrityError(
                f"manifest path changed while opening: {canonical_name}"
            )
        try:
            data = _read_opened_bytes(descriptor)
        except OSError as error:
            raise FixtureIntegrityError(
                f"could not read manifest file: {canonical_name}"
            ) from error
    finally:
        try:
            os.close(descriptor)
        except OSError:
            pass
    return target, data


def _read_opened_bytes(descriptor: int) -> bytes:
    chunks: list[bytes] = []
    while chunk := os.read(descriptor, 1024 * 1024):
        chunks.append(chunk)
    return b"".join(chunks)


def _build_runtime_artifacts(
    files: Mapping[str, _VerifiedRuntimeFile],
) -> tuple[ReplayRuntimeArtifact, ...]:
    artifacts: list[ReplayRuntimeArtifact] = []
    for relative_path, verified in files.items():
        parts = PurePosixPath(relative_path).parts
        if not parts or parts[0] not in _ARTIFACT_ROOTS:
            continue
        if parts[0] == "financial_rows":
            role = "financial_row"
            namespace = None
        elif parts[0] == "documents":
            role = "document"
            namespace = None
        else:
            role = "preseeded_ai_cache"
            namespace = parts[1]
        artifacts.append(
            ReplayRuntimeArtifact(
                relative_path=relative_path,
                sha256=verified.sha256,
                data=verified.data,
                role=role,
                namespace=namespace,
            )
        )
    return tuple(artifacts)


def _require_supported_runtime_path(relative: PurePosixPath) -> None:
    canonical_name = relative.as_posix()
    if canonical_name in _REQUIRED_RUNTIME_FILES:
        return
    parts = relative.parts
    if len(parts) >= 2 and parts[0] in {"financial_rows", "documents"}:
        return
    if (
        len(parts) == 3
        and parts[0] == "ai_cache"
        and parts[1] in _AI_CACHE_NAMESPACES
        and parts[2].endswith(".json")
        and _SHA256.fullmatch(parts[2][:-5]) is not None
    ):
        return
    raise FixtureIntegrityError(f"unsupported runtime manifest path: {canonical_name}")


def _resolve_case_directory(cases_root: Path, case_id: str) -> Path:
    if (
        not isinstance(case_id, str)
        or not case_id
        or case_id in {".", ".."}
        or _CASE_ID.fullmatch(case_id) is None
    ):
        raise ReplayCaseError("case_id must be one safe path component")
    try:
        root = Path(cases_root).resolve(strict=True)
    except OSError as error:
        raise ReplayCaseError("cases_root does not exist") from error
    if not root.is_dir():
        raise ReplayCaseError("cases_root must be a directory")
    unresolved = root / case_id
    if unresolved.is_symlink():
        raise ReplayCaseError("case_id directory cannot be a symlink")
    try:
        case_dir = unresolved.resolve(strict=True)
    except OSError as error:
        raise ReplayCaseError(f"Replay case does not exist: {case_id}") from error
    if root not in case_dir.parents or not case_dir.is_dir():
        raise ReplayCaseError("case_id escapes cases_root or is not a directory")
    return case_dir


def _load_manifest(case_dir: Path) -> ReplayManifest:
    _, data = _read_case_file(
        case_dir,
        PurePosixPath("manifest.yaml"),
        expected_identity=_expected_file_identity(case_dir),
    )
    try:
        payload = yaml.load(
            data.decode("utf-8"),
            Loader=_UniqueKeySafeLoader,
        )
        if not isinstance(payload, dict):
            raise ReplayCaseError("manifest.yaml must contain a mapping")
        return ReplayManifest.model_validate(_normalize_manifest_payload(payload))
    except (UnicodeError, yaml.YAMLError, ValidationError) as error:
        raise ReplayCaseError(f"invalid Replay manifest: {error}") from error


def _normalize_manifest_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Parse YAML scalars explicitly before the strict canonical model boundary."""
    normalized = dict(payload)
    raw_scope = normalized.get("scope")
    if isinstance(raw_scope, str):
        try:
            normalized["scope"] = AnalysisScope(raw_scope)
        except ValueError:
            pass
    raw_stages = normalized.get("stages")
    if isinstance(raw_stages, list):
        stages: list[Any] = []
        for raw_stage in raw_stages:
            if not isinstance(raw_stage, dict):
                stages.append(raw_stage)
                continue
            stage = dict(raw_stage)
            raw_datetime = stage.get("as_of_datetime")
            if isinstance(raw_datetime, str):
                try:
                    stage["as_of_datetime"] = datetime.fromisoformat(raw_datetime)
                except ValueError:
                    pass
            stages.append(stage)
        normalized["stages"] = stages
    return normalized


def _validate_manifest_timezone(manifest: ReplayManifest) -> None:
    try:
        zone = ZoneInfo(manifest.timezone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ReplayCaseError(
            f"invalid manifest timezone: {manifest.timezone}"
        ) from error
    for stage in manifest.stages:
        expected_offset = stage.as_of_datetime.astimezone(zone).utcoffset()
        if stage.as_of_datetime.utcoffset() != expected_offset:
            raise ReplayCaseError(
                f"stage {stage.name} offset does not match manifest timezone"
            )


def _validate_manifest_path(raw: str) -> PurePosixPath:
    if (
        not isinstance(raw, str)
        or not raw
        or "\x00" in raw
        or "\\" in raw
        or raw.startswith("/")
        or re.match(r"^[A-Za-z]:", raw)
    ):
        raise FixtureIntegrityError("manifest path must be a safe relative POSIX path")
    raw_parts = raw.split("/")
    if any(part in {"", ".", ".."} for part in raw_parts):
        raise FixtureIntegrityError("manifest path contains unsafe path components")
    if any(
        unicodedata.normalize("NFKC", part).strip(" .").casefold() == "expected.yaml"
        for part in raw_parts
    ):
        raise FixtureIntegrityError(
            "golden expected.yaml alias cannot be a runtime manifest file"
        )
    relative = PurePosixPath(raw)
    if relative.is_absolute() or relative.as_posix() != raw:
        raise FixtureIntegrityError("manifest path must be canonical and relative")
    return relative


def _resolve_manifest_file(case_dir: Path, relative: PurePosixPath) -> Path:
    current = case_dir
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise FixtureIntegrityError(
                f"manifest path cannot traverse a symlink: {relative.as_posix()}"
            )
    try:
        target = current.resolve(strict=True)
    except OSError as error:
        raise FixtureIntegrityError(
            f"missing manifest file: {relative.as_posix()}"
        ) from error
    if case_dir not in target.parents or not target.is_file():
        raise FixtureIntegrityError(
            f"manifest path is not a case-local regular file: {relative.as_posix()}"
        )
    return target


def _resolve_case_local_directory(case_dir: Path, name: str) -> Path:
    candidate = case_dir / name
    if candidate.is_symlink():
        raise ReplayCaseError(f"{name} directory cannot be a symlink")
    try:
        resolved = candidate.resolve(strict=False)
    except OSError as error:
        raise ReplayCaseError(f"invalid case-local {name} directory") from error
    if case_dir not in resolved.parents:
        raise ReplayCaseError(f"{name} directory escapes Replay case")
    if candidate.exists() and not candidate.is_dir():
        raise ReplayCaseError(f"{name} path must be a directory")
    return resolved


def _validate_runtime_artifact_closure(
    case_dir: Path,
    files: Mapping[str, _VerifiedRuntimeFile],
    financial_rows: Sequence[Mapping[str, Any]],
) -> None:
    referenced_financial_paths = _referenced_financial_artifacts(
        financial_rows,
        files,
    )
    declared_by_root = {
        root: {name for name in files if PurePosixPath(name).parts[0] == root}
        for root in _ARTIFACT_ROOTS
    }
    if declared_by_root["financial_rows"] != referenced_financial_paths:
        unreferenced = sorted(
            declared_by_root["financial_rows"] - referenced_financial_paths
        )
        raise FixtureIntegrityError(
            "unreferenced financial_rows manifest artifact: " + ", ".join(unreferenced)
        )

    for root in _ARTIFACT_ROOTS:
        actual = _inventory_case_artifacts(case_dir, root)
        declared = declared_by_root[root]
        unlisted = sorted(actual - declared)
        if unlisted:
            raise FixtureIntegrityError(
                f"unlisted runtime artifact under {root}: " + ", ".join(unlisted)
            )
        missing = sorted(declared - actual)
        if missing:
            raise FixtureIntegrityError(
                f"missing declared runtime artifact under {root}: " + ", ".join(missing)
            )


def _referenced_financial_artifacts(
    rows: Sequence[Mapping[str, Any]],
    files: Mapping[str, _VerifiedRuntimeFile],
) -> set[str]:
    referenced: set[str] = set()
    for index, row in enumerate(rows):
        raw_path = row.get("raw_rows_path")
        if not isinstance(raw_path, str):
            raise FixtureIntegrityError(
                f"financial raw_rows_path must be text at row {index}"
            )
        try:
            relative = _validate_manifest_path(raw_path)
        except FixtureIntegrityError as error:
            raise FixtureIntegrityError(
                f"financial raw_rows_path must be a safe case-relative path at row {index}"
            ) from error
        canonical_name = relative.as_posix()
        if len(relative.parts) < 2 or relative.parts[0] != "financial_rows":
            raise FixtureIntegrityError(
                f"financial raw_rows_path must be under financial_rows at row {index}"
            )
        if canonical_name not in files:
            raise FixtureIntegrityError(
                f"financial raw_rows_path must be manifest-listed: {canonical_name}"
            )
        referenced.add(canonical_name)
    return referenced


def _inventory_case_artifacts(case_dir: Path, root_name: str) -> set[str]:
    root = case_dir / root_name
    if root.is_symlink():
        raise FixtureIntegrityError(
            f"runtime artifact root cannot be a symlink: {root_name}"
        )
    if not root.exists():
        return set()
    if not root.is_dir():
        raise FixtureIntegrityError(
            f"runtime artifact root must be a directory: {root_name}"
        )

    inventory: set[str] = set()
    pending = [root]
    visited_directories: set[Path] = set()
    while pending:
        directory = pending.pop()
        try:
            resolved_directory = directory.resolve(strict=True)
            if (
                case_dir not in resolved_directory.parents
                or resolved_directory in visited_directories
            ):
                raise FixtureIntegrityError(
                    f"runtime artifact directory escapes or loops: {root_name}"
                )
            visited_directories.add(resolved_directory)
            entries = list(directory.iterdir())
        except FixtureIntegrityError:
            raise
        except OSError as error:
            raise FixtureIntegrityError(
                f"could not inspect runtime artifact directory: {root_name}"
            ) from error

        for entry in entries:
            if entry.is_symlink():
                raise FixtureIntegrityError(
                    "runtime artifact path cannot traverse a symlink: "
                    + entry.relative_to(case_dir).as_posix()
                )
            try:
                resolved_entry = entry.resolve(strict=True)
            except OSError as error:
                raise FixtureIntegrityError(
                    "could not resolve runtime artifact: "
                    + entry.relative_to(case_dir).as_posix()
                ) from error
            if case_dir not in resolved_entry.parents:
                raise FixtureIntegrityError(
                    "runtime artifact escapes Replay case: "
                    + entry.relative_to(case_dir).as_posix()
                )
            if entry.is_dir():
                pending.append(entry)
            elif entry.is_file():
                try:
                    entry_metadata = entry.stat(follow_symlinks=False)
                except OSError as error:
                    raise FixtureIntegrityError(
                        "could not inspect runtime artifact identity: "
                        + entry.relative_to(case_dir).as_posix()
                    ) from error
                if entry_metadata.st_nlink != 1:
                    raise FixtureIntegrityError(
                        "runtime artifact cannot be a hard link: "
                        + entry.relative_to(case_dir).as_posix()
                    )
                inventory.add(entry.relative_to(case_dir).as_posix())
            else:
                raise FixtureIntegrityError(
                    "runtime artifact must be a regular file or directory: "
                    + entry.relative_to(case_dir).as_posix()
                )
    return inventory


def _load_raw_case_files(
    files: Mapping[str, _VerifiedRuntimeFile],
) -> RawReplayPayloads:
    return RawReplayPayloads(
        disclosures=tuple(_read_row_payload(files["disclosures.json"])),
        cb_snapshots=tuple(_read_row_payload(files["cb_snapshots.json"])),
        financials=tuple(_read_row_payload(files["financials.json"])),
        history_events=tuple(_read_history_payload(files["history_events.json"])),
    )


def _read_json(file: _VerifiedRuntimeFile) -> Any:
    try:
        return json.loads(file.data.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as error:
        raise ReplayCaseError(
            f"invalid runtime JSON in {file.path.name}: {error}"
        ) from error


def _read_row_payload(file: _VerifiedRuntimeFile) -> list[dict[str, Any]]:
    payload = _read_json(file)
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict) and isinstance(payload.get("list"), list):
        rows = payload["list"]
    else:
        raise ReplayCaseError(
            f"{file.path.name} must be a row array or an object with a list array"
        )
    if any(not isinstance(row, dict) for row in rows):
        raise ReplayCaseError(f"{file.path.name} rows must be JSON objects")
    return [dict(row) for row in rows]


def _read_history_payload(file: _VerifiedRuntimeFile) -> list[dict[str, Any]]:
    payload = _read_json(file)
    if not isinstance(payload, list) or any(
        not isinstance(event, dict) for event in payload
    ):
        raise ReplayCaseError("history_events.json must be a canonical event array")
    return [dict(event) for event in payload]


def _validate_declared_replay_inputs(
    payloads: RawReplayPayloads,
    manifest: ReplayManifest,
    files: Mapping[str, _VerifiedRuntimeFile],
) -> None:
    disclosure_rows = _unique_raw_rows(
        payloads.disclosures,
        label="disclosure",
    )
    cb_rows = _unique_raw_rows(
        payloads.cb_snapshots,
        label="CB snapshot",
    )
    disclosures: dict[str, DisclosureSummary] = {}
    for submission_id, row in disclosure_rows.items():
        try:
            normalized = build_disclosure_summary(row)
        except NormalizationError as error:
            raise ReplayCaseError(
                f"could not normalize declared disclosure {submission_id}: {error}"
            ) from error
        if normalized is not None:
            disclosures[submission_id] = normalized

    declared_document_ids = set(manifest.document_backed_submission_ids)
    for submission_id, row in cb_rows.items():
        marker = row.get("_document_backed_sparse")
        if marker is not None and marker is not True:
            raise ReplayCaseError(
                "document-backed sparse marker must be true when supplied"
            )
        if marker is True and submission_id not in declared_document_ids:
            raise ReplayCaseError(
                "sparse CB row requires a manifest declaration"
            )

    allowed_sparse_keys = {
        "rcept_no",
        "corp_code",
        "received_at",
        "_document_backed_sparse",
    }
    for submission_id in manifest.document_backed_submission_ids:
        disclosure = disclosures.get(submission_id)
        if disclosure is None:
            raise ReplayCaseError(
                f"document-backed submission is not a target disclosure: {submission_id}"
            )
        raw_snapshot = cb_rows.get(submission_id)
        if raw_snapshot is None:
            raise ReplayCaseError(
                f"document-backed submission has no CB row: {submission_id}"
            )
        if raw_snapshot.get("corp_code") != disclosure.corp_code:
            raise ReplayCaseError(
                f"document-backed CB row corporation mismatch: {submission_id}"
            )
        document_path = f"documents/{submission_id}.zip"
        if document_path not in files:
            raise FixtureIntegrityError(
                f"document-backed submission requires artifact: {document_path}"
            )
        if raw_snapshot.get("_document_backed_sparse") is True and (
            set(raw_snapshot) - allowed_sparse_keys
        ):
            raise ReplayCaseError(
                f"sparse CB row cannot contain synthesized terms: {submission_id}"
            )

    extraction_ids: dict[str, None] = {
        submission_id: None
        for submission_id in manifest.document_backed_submission_ids
    }
    for link in manifest.correction_links:
        for submission_id in link.correction_submission_ids:
            extraction_ids.setdefault(submission_id, None)
    for submission_id in extraction_ids:
        document_path = f"documents/{submission_id}.zip"
        document = files.get(document_path)
        if document is None:
            raise FixtureIntegrityError(
                f"declared extraction requires artifact: {document_path}"
            )
        key = document_cache_key(
            document.data,
            _DOCUMENT_SCHEMA_VERSION,
            _DOCUMENT_ADAPTER_VERSION,
        )
        cache_path = f"ai_cache/document_ai/{key}.json"
        if cache_path not in files:
            raise FixtureIntegrityError(
                f"declared extraction requires preseeded cache: {cache_path}"
            )

    for link in manifest.correction_links:
        original = disclosures.get(link.original_submission_id)
        if original is None or original.is_correction:
            raise ReplayCaseError(
                "correction link requires one non-correction original disclosure"
            )
        previous_key = (
            original.receipt_date,
            original.submission_id,
        )
        for correction_id in link.correction_submission_ids:
            correction = disclosures.get(correction_id)
            if correction is None or not correction.is_correction:
                raise ReplayCaseError(
                    "correction link members must be correction disclosures"
                )
            if correction.corp_code != original.corp_code:
                raise ReplayCaseError(
                    "correction link members must use one corporation"
                )
            current_key = (
                correction.receipt_date,
                correction.submission_id,
            )
            if current_key <= previous_key:
                raise ReplayCaseError(
                    "correction link members must be chronological"
                )
            previous_key = current_key


def _unique_raw_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    label: str,
) -> dict[str, Mapping[str, Any]]:
    indexed: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        submission_id = row.get("rcept_no")
        if not isinstance(submission_id, str) or not submission_id:
            raise ReplayCaseError(f"{label} row requires rcept_no")
        if submission_id in indexed:
            raise ReplayCaseError(
                f"submission requires exactly one {label} row: {submission_id}"
            )
        indexed[submission_id] = row
    return indexed


def _normalize_visible_submissions(
    payloads: RawReplayPayloads,
    stage: ReplayStage,
    manifest: ReplayManifest,
) -> tuple[list[DisclosureSummary], list[CBSubmissionSnapshot]]:
    visible_order = list(stage.visible_submission_ids)
    visible = set(visible_order)
    disclosure_rows = _index_visible_raw_rows(
        payloads.disclosures,
        visible,
        label="disclosure",
    )
    cb_rows = _index_visible_raw_rows(
        payloads.cb_snapshots,
        visible,
        label="CB snapshot",
    )

    disclosures: list[DisclosureSummary] = []
    snapshots: list[CBSubmissionSnapshot] = []
    for submission_id in visible_order:
        try:
            _validate_raw_received_at(
                disclosure_rows[submission_id][0],
                stage,
                submission_id,
                label="disclosure",
            )
            _validate_raw_received_at(
                cb_rows[submission_id][0],
                stage,
                submission_id,
                label="CB snapshot",
            )
            disclosure = build_disclosure_summary(disclosure_rows[submission_id][0])
            if disclosure is None:
                raise ReplayCaseError(
                    f"visible submission is not the target filing: {submission_id}"
                )
            raw_snapshot = cb_rows[submission_id][0]
            sparse_marker = raw_snapshot.get("_document_backed_sparse")
            if sparse_marker not in {None, True}:
                raise ReplayCaseError(
                    "document-backed sparse marker must be true when supplied"
                )
            if (
                sparse_marker is True
                and submission_id
                not in manifest.document_backed_submission_ids
            ):
                raise ReplayCaseError(
                    "sparse CB row requires a manifest declaration"
                )
            snapshot = build_cb_snapshot(
                raw_snapshot,
                disclosure,
                document_backed_sparse=sparse_marker is True,
            )
        except NormalizationError as error:
            raise ReplayCaseError(
                f"could not normalize visible submission {submission_id}: {error}"
            ) from error
        disclosures.append(disclosure)
        snapshots.append(snapshot)
    return disclosures, snapshots


def _validate_raw_received_at(
    row: Mapping[str, Any],
    stage: ReplayStage,
    submission_id: str,
    *,
    label: str,
) -> None:
    if "received_at" not in row:
        return
    raw_received_at = row["received_at"]
    if not isinstance(raw_received_at, str):
        raise ReplayCaseError(
            f"visible {label} {submission_id} received_at must be ISO datetime text"
        )
    try:
        received_at = datetime.fromisoformat(raw_received_at)
    except ValueError as error:
        raise ReplayCaseError(
            f"visible {label} {submission_id} received_at is invalid"
        ) from error
    if received_at.tzinfo is None or received_at.utcoffset() is None:
        raise ReplayCaseError(
            f"visible {label} {submission_id} received_at must be timezone-aware"
        )
    if received_at > stage.as_of_datetime:
        raise ReplayCaseError(
            f"visible {label} {submission_id} received_at exceeds stage cutoff"
        )


def _index_visible_raw_rows(
    rows: Sequence[Mapping[str, Any]],
    visible: set[str],
    *,
    label: str,
) -> dict[str, list[Mapping[str, Any]]]:
    indexed = {submission_id: [] for submission_id in visible}
    for row in rows:
        raw_id = row.get("rcept_no")
        if not isinstance(raw_id, str) or not raw_id or raw_id != raw_id.strip():
            raise ReplayCaseError(f"raw {label} row requires an exact rcept_no")
        if raw_id in indexed:
            indexed[raw_id].append(row)
    for submission_id, matches in indexed.items():
        if len(matches) != 1:
            raise ReplayCaseError(
                f"visible ID {submission_id} requires exactly one {label}"
            )
    return indexed


def _normalize_stage_financials(
    rows: Sequence[Mapping[str, Any]], stage: ReplayStage
) -> list[FinancialReportCandidate]:
    candidates: list[FinancialReportCandidate] = []
    stage_date = stage.as_of_datetime.date()
    for row in rows:
        try:
            raw_date = parse_date(row.get("rcept_dt"))
            if raw_date is None:
                raise FinancialNormalizationError("rcept_dt cannot be blank")
            if raw_date > stage_date:
                continue
            candidates.append(build_financial_report_candidate(row))
        except (NormalizationError, FinancialNormalizationError) as error:
            raise ReplayCaseError(
                f"could not normalize financial candidate: {error}"
            ) from error
    return candidates


def _normalize_history_events(
    rows: Sequence[Mapping[str, Any]],
) -> list[CBEvent]:
    try:
        events = [
            CBEvent.model_validate_json(
                json.dumps(row, ensure_ascii=False, separators=(",", ":"))
            )
            for row in rows
        ]
        return EventRegistry(events=events).events
    except ValidationError as error:
        raise ReplayCaseError(f"invalid canonical history_events: {error}") from error
