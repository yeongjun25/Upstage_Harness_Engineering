"""Secure, cutoff-aware loader for immutable SignalDART Replay cases.

Only this ingestion boundary sees raw OpenDART ``rcept_no`` keys.  Runtime
files are verified before parsing, stage visibility is exact for target
disclosures/CB snapshots, and human-authored ``expected.yaml`` is never opened.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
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
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_CASE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")


class ReplayCaseError(ValueError):
    """A Replay case cannot be safely promoted to canonical runtime input."""


class FixtureIntegrityError(ReplayCaseError):
    """A declared runtime file is missing, unsafe, or has changed bytes."""


@dataclass(frozen=True)
class RawReplayPayloads:
    """Verified raw payloads kept private to the ingestion boundary."""

    disclosures: tuple[dict[str, Any], ...]
    cb_snapshots: tuple[dict[str, Any], ...]
    financials: tuple[dict[str, Any], ...]
    history_events: tuple[dict[str, Any], ...]


def load_replay_case(
    cases_root: Path, case_id: str, stage_name: str
) -> ReplayBundle:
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

    verified_paths = verify_manifest_checksums(case_dir, manifest.files)
    payloads = _load_raw_case_files(verified_paths)
    disclosures, snapshots = _normalize_visible_submissions(payloads, stage)
    financial_candidates = _normalize_stage_financials(payloads.financials, stage)
    history_events = _normalize_history_events(payloads.history_events)

    documents_dir = _resolve_case_local_directory(case_dir, "documents")
    ai_cache_dir = _resolve_case_local_directory(case_dir, "ai_cache")
    try:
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
        )
    except ValidationError as error:
        raise ReplayCaseError(f"invalid Replay bundle: {error}") from error


def verify_manifest_checksums(
    case_dir: Path, files: Sequence[ManifestFile]
) -> dict[str, Path]:
    """Validate safe manifest file paths and exact SHA-256 bytes before parsing."""
    if not files:
        raise FixtureIntegrityError("manifest has no runtime files")

    verified: dict[str, Path] = {}
    for item in files:
        relative = _validate_manifest_path(item.path)
        canonical_name = relative.as_posix()
        if canonical_name == "expected.yaml":
            raise FixtureIntegrityError(
                "expected.yaml cannot be a runtime manifest file"
            )
        if canonical_name in verified:
            raise FixtureIntegrityError(
                f"duplicate manifest path: {canonical_name}"
            )
        if _SHA256.fullmatch(item.sha256) is None:
            raise FixtureIntegrityError(
                f"invalid lowercase sha256 for manifest path: {canonical_name}"
            )
        target = _resolve_manifest_file(case_dir, relative)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if digest != item.sha256:
            raise FixtureIntegrityError(
                f"checksum mismatch for manifest path: {canonical_name}"
            )
        verified[canonical_name] = target

    missing = sorted(_REQUIRED_RUNTIME_FILES.difference(verified))
    if missing:
        raise FixtureIntegrityError(
            "manifest is missing required runtime files: " + ", ".join(missing)
        )
    return verified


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
    path = case_dir / "manifest.yaml"
    if path.is_symlink():
        raise FixtureIntegrityError("manifest.yaml cannot be a symlink")
    try:
        resolved = path.resolve(strict=True)
        if resolved.parent != case_dir or not resolved.is_file():
            raise FixtureIntegrityError("manifest.yaml must be a case-local file")
        payload = yaml.safe_load(resolved.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ReplayCaseError("manifest.yaml must contain a mapping")
        return ReplayManifest.model_validate(_normalize_manifest_payload(payload))
    except (OSError, UnicodeError, yaml.YAMLError, ValidationError) as error:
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


def _load_raw_case_files(paths: Mapping[str, Path]) -> RawReplayPayloads:
    return RawReplayPayloads(
        disclosures=tuple(_read_row_payload(paths["disclosures.json"])),
        cb_snapshots=tuple(_read_row_payload(paths["cb_snapshots.json"])),
        financials=tuple(_read_row_payload(paths["financials.json"])),
        history_events=tuple(_read_history_payload(paths["history_events.json"])),
    )


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ReplayCaseError(f"invalid runtime JSON in {path.name}: {error}") from error


def _read_row_payload(path: Path) -> list[dict[str, Any]]:
    payload = _read_json(path)
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict) and isinstance(payload.get("list"), list):
        rows = payload["list"]
    else:
        raise ReplayCaseError(
            f"{path.name} must be a row array or an object with a list array"
        )
    if any(not isinstance(row, dict) for row in rows):
        raise ReplayCaseError(f"{path.name} rows must be JSON objects")
    return [dict(row) for row in rows]


def _read_history_payload(path: Path) -> list[dict[str, Any]]:
    payload = _read_json(path)
    if not isinstance(payload, list) or any(
        not isinstance(event, dict) for event in payload
    ):
        raise ReplayCaseError("history_events.json must be a canonical event array")
    return [dict(event) for event in payload]


def _normalize_visible_submissions(
    payloads: RawReplayPayloads, stage: ReplayStage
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
            disclosure = build_disclosure_summary(
                disclosure_rows[submission_id][0]
            )
            if disclosure is None:
                raise ReplayCaseError(
                    f"visible submission is not the target filing: {submission_id}"
                )
            snapshot = build_cb_snapshot(
                cb_rows[submission_id][0],
                disclosure,
            )
        except NormalizationError as error:
            raise ReplayCaseError(
                f"could not normalize visible submission {submission_id}: {error}"
            ) from error
        disclosures.append(disclosure)
        snapshots.append(snapshot)
    return disclosures, snapshots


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
