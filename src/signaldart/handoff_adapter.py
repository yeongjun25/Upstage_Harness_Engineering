"""Offline adapter for checksum-bound teammate OpenDART handoff bundles."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal, Mapping, Sequence
from urllib.parse import urlsplit

import yaml
from pydantic import ValidationError, model_validator

from .ai_cache import ValidatedJsonCache
from .disclosure_pipeline import (
    NormalizationError,
    build_cb_snapshot,
    build_disclosure_summary,
)
from .event_registry import (
    match_or_create_event,
    replace_event,
)
from .document_ai import _document_schema, document_cache_key
from .replay_loader import load_replay_case
from .reporting import _promote_noreplace
from .schemas import (
    AnalysisScope,
    CorpCode,
    DocumentExtraction,
    EventRegistry,
    FinancialStatementDivision,
    ManifestFile,
    ReplayManifest,
    ReplayCorrectionLink,
    ReplayStage,
    ReportCode,
    StrictModel,
    SubmissionId,
    WatchlistEntry,
)


_BUNDLE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_ROLE_ROOTS = {
    "disclosure_page": ("disclosures", ".json"),
    "cb_response": ("cb", ".json"),
    "financial_rows": ("financials", ".json"),
    "document": ("documents", ".zip"),
}
_CREDENTIAL_KEYS = (
    b'"crtfc_key"',
    b'"api_key"',
    b'"apikey"',
    b'"authorization"',
)
_DOCUMENT_SCHEMA_VERSION = "1.0"
_DOCUMENT_ADAPTER_VERSION = "upstage-document-parse-v2"


class HandoffError(ValueError):
    """A teammate handoff cannot be consumed safely."""


class HandoffValidationError(HandoffError):
    """The handoff manifest or stage plan violates its declared contract."""


class HandoffIntegrityError(HandoffError):
    """The handoff filesystem does not match the checksum-bound manifest."""


class HandoffQuery(StrictModel):
    start_date: date
    end_date: date

    @model_validator(mode="after")
    def validate_order(self) -> "HandoffQuery":
        if self.start_date > self.end_date:
            raise ValueError("query start_date must not be after end_date")
        return self


class HandoffFileSpec(StrictModel):
    path: str
    role: Literal[
        "disclosure_page",
        "cb_response",
        "financial_rows",
        "document",
    ]
    corp_code: CorpCode
    sha256: str
    endpoint: str
    collected_at: datetime
    submission_ids: tuple[SubmissionId, ...] = ()
    financial_submission_id: SubmissionId | None = None
    receipt_date: date | None = None
    business_year: int | None = None
    report_code: ReportCode | None = None
    fs_div: FinancialStatementDivision | None = None

    @model_validator(mode="after")
    def validate_role_context(self) -> "HandoffFileSpec":
        if not _SHA256.fullmatch(self.sha256):
            raise ValueError("sha256 must be 64 lowercase hexadecimal characters")
        if self.collected_at.tzinfo is None or self.collected_at.utcoffset() is None:
            raise ValueError("collected_at must be timezone-aware")
        if len(self.submission_ids) != len(set(self.submission_ids)):
            raise ValueError("submission_ids cannot contain duplicates")
        financial_context = (
            self.financial_submission_id,
            self.receipt_date,
            self.business_year,
            self.report_code,
            self.fs_div,
        )
        if self.role == "financial_rows":
            if any(value is None for value in financial_context):
                raise ValueError(
                    "financial request context requires submission, receipt date, "
                    "business year, report code, and fs_div"
                )
            if self.business_year is not None and self.business_year < 1900:
                raise ValueError("financial request context has invalid business year")
        elif any(value is not None for value in financial_context):
            raise ValueError(
                "financial request context is forbidden for non-financial roles"
            )
        return self


class HandoffManifest(StrictModel):
    bundle_id: str
    source: Literal["OpenDART"]
    timezone: Literal["Asia/Seoul"]
    query: HandoffQuery
    files: tuple[HandoffFileSpec, ...]

    @model_validator(mode="after")
    def validate_identity(self) -> "HandoffManifest":
        if not _BUNDLE_ID.fullmatch(self.bundle_id):
            raise ValueError("bundle_id must be a path-safe ASCII identifier")
        paths = [item.path for item in self.files]
        if len(paths) != len(set(paths)):
            raise ValueError("handoff file paths cannot contain duplicates")
        return self


class HandoffStagePlan(StrictModel):
    case_id: str
    scope: AnalysisScope
    watchlist_path: str
    history_seed_submission_ids: tuple[SubmissionId, ...] = ()
    document_backed_submission_ids: tuple[SubmissionId, ...] = ()
    correction_links: tuple[ReplayCorrectionLink, ...] = ()
    stages: tuple[ReplayStage, ...]

    @model_validator(mode="after")
    def validate_plan(self) -> "HandoffStagePlan":
        if not _BUNDLE_ID.fullmatch(self.case_id):
            raise ValueError("case_id must be a path-safe ASCII identifier")
        if not self.stages:
            raise ValueError("stage plan requires at least one stage")
        if len(self.history_seed_submission_ids) != len(
            set(self.history_seed_submission_ids)
        ):
            raise ValueError("history seed submission IDs cannot contain duplicates")
        names = [stage.name for stage in self.stages]
        if len(names) != len(set(names)):
            raise ValueError("stage names cannot contain duplicates")
        for previous, current in zip(self.stages, self.stages[1:]):
            if current.as_of_datetime <= previous.as_of_datetime:
                raise ValueError("stages must be strictly chronological")
            if not set(previous.visible_submission_ids).issubset(
                current.visible_submission_ids
            ):
                raise ValueError("stage visibility must be cumulative")
        visible = {
            submission_id
            for stage in self.stages
            for submission_id in stage.visible_submission_ids
        }
        if visible.intersection(self.history_seed_submission_ids):
            raise ValueError("history seed and visible submission IDs must be disjoint")
        ReplayManifest(
            case_id=self.case_id,
            timezone="Asia/Seoul",
            scope=self.scope,
            watchlist_path=self.watchlist_path,
            document_backed_submission_ids=self.document_backed_submission_ids,
            correction_links=self.correction_links,
            stages=self.stages,
        )
        return self


@dataclass(frozen=True, slots=True)
class VerifiedHandoffFile:
    relative_path: str
    spec: HandoffFileSpec
    data: bytes


@dataclass(frozen=True, slots=True)
class HandoffBundle:
    root: Path
    manifest: HandoffManifest
    files: tuple[VerifiedHandoffFile, ...]

    def file(self, relative_path: str) -> VerifiedHandoffFile:
        for item in self.files:
            if item.relative_path == relative_path:
                return item
        raise KeyError(f"handoff file is not loaded: {relative_path}")


class _UniqueKeySafeLoader(yaml.SafeLoader):
    """YAML loader that rejects duplicate mapping keys."""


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


def load_handoff_bundle(root: Path) -> HandoffBundle:
    """Load exact manifest-listed bytes without following filesystem links."""
    source_root = _validated_root(root)
    manifest_path = source_root / "handoff-manifest.yaml"
    manifest_bytes = _read_regular_unlinked(manifest_path, source_root)
    manifest = _parse_yaml_model(
        manifest_bytes,
        HandoffManifest,
        label="handoff manifest",
    )
    assert isinstance(manifest, HandoffManifest)

    expected: dict[str, HandoffFileSpec] = {}
    for spec in manifest.files:
        relative = _validate_source_path(spec)
        expected[relative.as_posix()] = spec
        _validate_endpoint(spec)

    actual = _inventory_source_files(source_root)
    expected_paths = set(expected)
    if actual - expected_paths:
        raise HandoffIntegrityError(
            "unlisted handoff files: " + ", ".join(sorted(actual - expected_paths))
        )
    if expected_paths - actual:
        raise HandoffIntegrityError(
            "missing handoff files: " + ", ".join(sorted(expected_paths - actual))
        )

    verified: list[VerifiedHandoffFile] = []
    disclosure_companies: set[str] = set()
    all_companies: set[str] = set()
    for relative_path in sorted(expected):
        spec = expected[relative_path]
        path = source_root.joinpath(*PurePosixPath(relative_path).parts)
        data = _read_regular_unlinked(path, source_root)
        if hashlib.sha256(data).hexdigest() != spec.sha256:
            raise HandoffIntegrityError(
                f"handoff checksum mismatch: {relative_path}"
            )
        if path.suffix.lower() in {".json", ".yaml", ".yml", ".txt"}:
            lowered = data.lower()
            if any(key in lowered for key in _CREDENTIAL_KEYS):
                raise HandoffIntegrityError(
                    f"credential key found in handoff payload: {relative_path}"
                )
        all_companies.add(spec.corp_code)
        if spec.role == "disclosure_page":
            disclosure_companies.add(spec.corp_code)
        verified.append(
            VerifiedHandoffFile(
                relative_path=relative_path,
                spec=spec,
                data=data,
            )
        )
    if all_companies - disclosure_companies:
        raise HandoffIntegrityError(
            "every handoff company requires a disclosure page: "
            + ", ".join(sorted(all_companies - disclosure_companies))
        )
    return HandoffBundle(
        root=source_root,
        manifest=manifest,
        files=tuple(verified),
    )


def load_stage_plan(path: Path) -> HandoffStagePlan:
    """Load a human-authored Replay stage plan with strict chronology."""
    try:
        data = path.read_bytes()
    except OSError as error:
        raise HandoffValidationError(f"could not read stage plan: {error}") from error
    plan = _parse_yaml_model(data, HandoffStagePlan, label="stage plan")
    assert isinstance(plan, HandoffStagePlan)
    return plan


def build_replay_case(
    bundle: HandoffBundle,
    stage_plan: HandoffStagePlan,
    watchlist: Sequence[WatchlistEntry],
    output_root: Path,
    *,
    preseeded_document_cache_root: Path | None = None,
) -> Path:
    """Build, round-trip validate, and atomically promote one Replay case."""
    _validate_watchlist_scope(bundle, watchlist, stage_plan.scope)
    disclosure_rows = _consolidated_rows(bundle, "disclosure_page")
    disclosure_rows = [
        row
        for row in disclosure_rows
        if build_disclosure_summary(row) is not None
    ]
    cb_rows = _consolidated_rows(bundle, "cb_response")
    disclosures_by_id = _index_submission_rows(
        disclosure_rows,
        label="disclosure",
    )
    cb_by_id = _index_submission_rows(cb_rows, label="CB")
    required_ids = set(stage_plan.history_seed_submission_ids)
    required_ids.update(
        submission_id
        for stage in stage_plan.stages
        for submission_id in stage.visible_submission_ids
    )
    document_ids = {
        submission_id
        for source in bundle.files
        if source.spec.role == "document"
        for submission_id in source.spec.submission_ids
    }
    sparse_rows = _require_submission_closure(
        required_ids,
        disclosures_by_id,
        cb_by_id,
        set(stage_plan.document_backed_submission_ids),
        document_ids,
    )
    cb_rows.extend(sparse_rows)

    output_root_resolved = output_root.resolve()
    output_root_resolved.mkdir(parents=True, exist_ok=True)
    final_case = output_root_resolved / stage_plan.case_id
    if final_case.exists():
        raise FileExistsError(f"Replay case already exists: {stage_plan.case_id}")
    staging_parent = Path(
        tempfile.mkdtemp(
            prefix=".s-",
            dir=output_root_resolved.parent,
        )
    )
    staging_case = staging_parent / stage_plan.case_id
    staging_case.mkdir()
    try:
        generated: dict[str, bytes] = {
            "disclosures.json": _json_document({"list": disclosure_rows}),
            "cb_snapshots.json": _json_document({"list": cb_rows}),
        }
        financial_index, financial_artifacts = _build_financial_artifacts(bundle)
        generated["financials.json"] = _json_document(
            {"list": financial_index}
        )
        generated["history_events.json"] = _json_document(
            _build_history_events(
                stage_plan.history_seed_submission_ids,
                disclosures_by_id,
                cb_by_id,
            )
        )
        generated.update(financial_artifacts)
        generated.update(_document_artifacts(bundle))
        generated.update(
            _preseeded_document_cache_artifacts(
                bundle,
                stage_plan,
                preseeded_document_cache_root,
            )
        )
        for relative_path, data in sorted(generated.items()):
            destination = staging_case.joinpath(
                *PurePosixPath(relative_path).parts
            )
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(data)

        manifest = ReplayManifest(
            case_id=stage_plan.case_id,
            timezone=bundle.manifest.timezone,
            scope=stage_plan.scope,
            watchlist_path=stage_plan.watchlist_path,
            document_backed_submission_ids=(
                stage_plan.document_backed_submission_ids
            ),
            correction_links=stage_plan.correction_links,
            stages=stage_plan.stages,
            files=tuple(
                ManifestFile(
                    path=relative_path,
                    sha256=hashlib.sha256(data).hexdigest(),
                )
                for relative_path, data in sorted(generated.items())
            ),
        )
        (staging_case / "manifest.yaml").write_text(
            yaml.safe_dump(
                manifest.model_dump(mode="json"),
                allow_unicode=True,
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        for stage in stage_plan.stages:
            load_replay_case(staging_parent, stage_plan.case_id, stage.name)
        _promote_noreplace(staging_case, final_case)
    except Exception:
        if staging_parent.exists():
            shutil.rmtree(staging_parent)
        raise
    if staging_parent.exists():
        staging_parent.rmdir()
    return final_case


def _parse_yaml_model(
    data: bytes,
    model: type[HandoffManifest] | type[HandoffStagePlan],
    *,
    label: str,
) -> HandoffManifest | HandoffStagePlan:
    try:
        payload = yaml.load(data.decode("utf-8"), Loader=_UniqueKeySafeLoader)
        encoded = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        )
        return model.model_validate_json(encoded)
    except (UnicodeDecodeError, yaml.YAMLError, TypeError, ValidationError) as error:
        raise HandoffValidationError(f"invalid {label}: {error}") from error


def _validate_watchlist_scope(
    bundle: HandoffBundle,
    watchlist: Sequence[WatchlistEntry],
    scope: AnalysisScope,
) -> None:
    active = tuple(entry for entry in watchlist if entry.active)
    codes = [entry.corp_code for entry in active]
    if len(active) != 8 or len(codes) != len(set(codes)):
        raise HandoffValidationError(
            "adapter requires exactly eight unique active watchlist companies"
        )
    disclosure_codes = {
        item.spec.corp_code
        for item in bundle.files
        if item.spec.role == "disclosure_page"
    }
    if scope is AnalysisScope.PILOT:
        if len(disclosure_codes) != 1:
            raise HandoffValidationError(
                "pilot handoff must contain exactly one disclosure company"
            )
        if any(
            item.spec.corp_code not in disclosure_codes
            for item in bundle.files
        ):
            raise HandoffValidationError(
                "pilot handoff contains a corporation outside its case"
            )
        return
    if disclosure_codes != set(codes):
        raise HandoffValidationError(
            "handoff disclosure companies must exactly match the active watchlist"
        )
    if any(item.spec.corp_code not in disclosure_codes for item in bundle.files):
        raise HandoffValidationError(
            "handoff contains a corporation outside the active watchlist"
        )


def _consolidated_rows(
    bundle: HandoffBundle,
    role: Literal["disclosure_page", "cb_response"],
) -> list[dict[str, Any]]:
    by_receipt: dict[str, dict[str, Any]] = {}
    for source in bundle.files:
        if source.spec.role != role:
            continue
        rows = _opendart_rows(source)
        receipts: list[str] = []
        for row in rows:
            corp_code = row.get("corp_code")
            if corp_code is not None and corp_code != source.spec.corp_code:
                raise HandoffValidationError(
                    f"{role} row corporation conflicts with manifest context"
                )
            receipt = row.get("rcept_no")
            if not isinstance(receipt, str) or not receipt:
                raise HandoffValidationError(f"{role} row requires rcept_no")
            receipts.append(receipt)
            existing = by_receipt.get(receipt)
            if existing is not None and existing != row:
                raise HandoffValidationError(
                    f"contradictory duplicate {role} row: {receipt}"
                )
            by_receipt.setdefault(receipt, row)
        if tuple(receipts) != source.spec.submission_ids:
            raise HandoffValidationError(
                f"{role} manifest submission_ids do not match response rows"
            )
    return [by_receipt[key] for key in sorted(by_receipt)]


def _opendart_rows(source: VerifiedHandoffFile) -> list[dict[str, Any]]:
    payload = _decode_unique_json(source.data, source.relative_path)
    if not isinstance(payload, dict):
        raise HandoffValidationError(
            f"OpenDART source must be a JSON object: {source.relative_path}"
        )
    status = payload.get("status")
    if status == "013":
        return []
    if status != "000":
        raise HandoffValidationError(
            f"OpenDART source has non-success status: {source.relative_path}"
        )
    rows = payload.get("list")
    if not isinstance(rows, list) or any(
        not isinstance(row, dict) for row in rows
    ):
        raise HandoffValidationError(
            f"OpenDART source requires an object list: {source.relative_path}"
        )
    return [dict(row) for row in rows]


def _decode_unique_json(data: bytes, label: str) -> Any:
    def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise HandoffValidationError(
                    f"duplicate JSON key in handoff source {label}: {key}"
                )
            result[key] = value
        return result

    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=unique_object)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise HandoffValidationError(
            f"invalid JSON handoff source {label}: {error}"
        ) from error


def _index_submission_rows(
    rows: Sequence[Mapping[str, Any]],
    *,
    label: str,
) -> dict[str, Mapping[str, Any]]:
    indexed: dict[str, Mapping[str, Any]] = {}
    for row in rows:
        receipt = row.get("rcept_no")
        if not isinstance(receipt, str) or not receipt:
            raise HandoffValidationError(f"{label} row requires rcept_no")
        if receipt in indexed:
            raise HandoffValidationError(
                f"duplicate {label} submission row: {receipt}"
            )
        indexed[receipt] = row
    return indexed


def _require_submission_closure(
    required_ids: set[str],
    disclosures: Mapping[str, Mapping[str, Any]],
    cb_rows: dict[str, Mapping[str, Any]],
    document_backed_ids: set[str],
    document_ids: set[str],
) -> list[dict[str, Any]]:
    missing_disclosures = sorted(required_ids - set(disclosures))
    missing_cb: list[str] = []
    missing_documents: list[str] = []
    sparse_rows: list[dict[str, Any]] = []
    for submission_id in sorted(required_ids - set(cb_rows)):
        if submission_id not in document_backed_ids:
            missing_cb.append(submission_id)
            continue
        if submission_id not in document_ids:
            missing_documents.append(submission_id)
            continue
        disclosure = disclosures.get(submission_id)
        if disclosure is None:
            continue
        sparse_row = {
            "rcept_no": submission_id,
            "corp_code": disclosure["corp_code"],
            "_document_backed_sparse": True,
        }
        cb_rows[submission_id] = sparse_row
        sparse_rows.append(sparse_row)
    if missing_disclosures or missing_cb or missing_documents:
        details = []
        if missing_disclosures:
            details.append(
                "missing disclosures: " + ", ".join(missing_disclosures)
            )
        if missing_cb:
            details.append("missing CB rows: " + ", ".join(missing_cb))
        if missing_documents:
            details.append(
                "missing document archives: " + ", ".join(missing_documents)
            )
        raise HandoffValidationError("; ".join(details))
    return sparse_rows


def _build_financial_artifacts(
    bundle: HandoffBundle,
) -> tuple[list[dict[str, object]], dict[str, bytes]]:
    candidates: list[dict[str, object]] = []
    artifacts: dict[str, bytes] = {}
    candidate_keys: set[tuple[str, str]] = set()
    for source in bundle.files:
        spec = source.spec
        if spec.role != "financial_rows":
            continue
        assert spec.financial_submission_id is not None
        assert spec.receipt_date is not None
        assert spec.business_year is not None
        assert spec.report_code is not None
        assert spec.fs_div is not None
        key = (spec.financial_submission_id, spec.fs_div)
        if key in candidate_keys:
            raise HandoffValidationError(
                "duplicate financial submission and fs_div context"
            )
        candidate_keys.add(key)
        rows = _opendart_rows(source)
        relative_path = (
            "financial_rows/"
            f"{spec.financial_submission_id}-{spec.fs_div}.json"
        )
        if relative_path in artifacts:
            raise HandoffValidationError(
                f"duplicate generated financial path: {relative_path}"
            )
        envelope = {
            "request_context": {
                "corp_code": spec.corp_code,
                "business_year": spec.business_year,
                "report_code": spec.report_code,
                "fs_div": spec.fs_div,
                "raw_sha256": spec.sha256,
            },
            "list": rows,
        }
        artifacts[relative_path] = _json_document(envelope)
        candidates.append(
            {
                "corp_code": spec.corp_code,
                "rcept_dt": spec.receipt_date.strftime("%Y%m%d"),
                "rcept_no": spec.financial_submission_id,
                "bsns_year": str(spec.business_year),
                "reprt_code": spec.report_code,
                "fs_div": spec.fs_div,
                "raw_rows_path": relative_path,
            }
        )
    return (
        sorted(
            candidates,
            key=lambda row: (
                str(row["rcept_dt"]),
                str(row["rcept_no"]),
                str(row["fs_div"]),
            ),
        ),
        artifacts,
    )


def _build_history_events(
    seed_ids: Sequence[str],
    disclosures: Mapping[str, Mapping[str, Any]],
    cb_rows: Mapping[str, Mapping[str, Any]],
) -> list[dict[str, Any]]:
    normalized: list[tuple[Any, Any]] = []
    for submission_id in seed_ids:
        try:
            disclosure = build_disclosure_summary(disclosures[submission_id])
            if disclosure is None:
                raise HandoffValidationError(
                    f"history seed is not a target CB filing: {submission_id}"
                )
            snapshot = build_cb_snapshot(cb_rows[submission_id], disclosure)
        except (NormalizationError, KeyError) as error:
            raise HandoffValidationError(
                f"could not normalize history seed {submission_id}: {error}"
            ) from error
        normalized.append((disclosure, snapshot))
    normalized.sort(
        key=lambda item: (item[0].receipt_date, item[0].submission_id)
    )

    registry = EventRegistry()
    for disclosure, snapshot in normalized:
        result = match_or_create_event(disclosure, snapshot, registry)
        if result.event is None:
            raise HandoffValidationError(
                f"history seed correction is unmatched: {disclosure.submission_id}"
            )
        if disclosure.is_correction:
            if not result.matched:
                raise HandoffValidationError(
                    f"history seed correction is unmatched: "
                    f"{disclosure.submission_id}"
                )
            registry = replace_event(registry, result.event)
        else:
            registry = EventRegistry(events=[*registry.events, result.event])
    return [event.model_dump(mode="json") for event in registry.events]


def _document_artifacts(bundle: HandoffBundle) -> dict[str, bytes]:
    artifacts: dict[str, bytes] = {}
    for source in bundle.files:
        if source.spec.role != "document":
            continue
        relative_path = source.relative_path
        if relative_path in artifacts:
            raise HandoffValidationError(
                f"duplicate document path: {relative_path}"
            )
        artifacts[relative_path] = source.data
    return artifacts


def _preseeded_document_cache_artifacts(
    bundle: HandoffBundle,
    stage_plan: HandoffStagePlan,
    cache_root: Path | None,
) -> dict[str, bytes]:
    submission_ids = _planned_document_extraction_ids(stage_plan)
    if not submission_ids:
        return {}
    if cache_root is None:
        raise HandoffValidationError(
            "document-backed Replay plan requires a preseeded cache root"
        )
    try:
        if cache_root.is_symlink():
            raise HandoffValidationError(
                "preseeded cache root cannot be a symlink"
            )
        resolved_root = cache_root.resolve(strict=True)
    except HandoffValidationError:
        raise
    except OSError as error:
        raise HandoffValidationError(
            "preseeded cache root is unavailable"
        ) from error
    if not resolved_root.is_dir():
        raise HandoffValidationError(
            "preseeded cache root must be a directory"
        )

    documents = {
        source.spec.submission_ids[0]: source
        for source in bundle.files
        if source.spec.role == "document"
        and len(source.spec.submission_ids) == 1
    }
    cache = ValidatedJsonCache(resolved_root)
    generated: dict[str, bytes] = {}
    schema = _document_schema()
    for submission_id in submission_ids:
        source = documents.get(submission_id)
        if source is None:
            raise HandoffValidationError(
                f"preseeded cache source document is missing: {submission_id}"
            )
        key = document_cache_key(
            source.data,
            _DOCUMENT_SCHEMA_VERSION,
            _DOCUMENT_ADAPTER_VERSION,
        )
        path = cache.cache_path(
            stage_plan.case_id,
            "document_ai",
            key,
        )
        try:
            retained = _read_regular_unlinked(path, resolved_root)
        except HandoffIntegrityError as error:
            raise HandoffValidationError(
                f"preseeded cache record is unsafe: {submission_id}"
            ) from error
        lookup = cache.read(
            stage_plan.case_id,
            "document_ai",
            key,
            _DOCUMENT_SCHEMA_VERSION,
            _DOCUMENT_ADAPTER_VERSION,
            DocumentExtraction,
            json_schema=schema,
            expected_submission_id=submission_id,
        )
        if lookup.payload is None or lookup.warning_codes:
            raise HandoffValidationError(
                f"preseeded cache record is invalid: {submission_id}"
            )
        try:
            if _read_regular_unlinked(path, resolved_root) != retained:
                raise HandoffValidationError(
                    f"preseeded cache record changed while reading: {submission_id}"
                )
        except HandoffIntegrityError as error:
            raise HandoffValidationError(
                f"preseeded cache record is unsafe: {submission_id}"
            ) from error
        generated[f"ai_cache/document_ai/{key}.json"] = retained
    return generated


def _planned_document_extraction_ids(
    stage_plan: HandoffStagePlan,
) -> tuple[str, ...]:
    ordered: dict[str, None] = {
        submission_id: None
        for submission_id in stage_plan.document_backed_submission_ids
    }
    for link in stage_plan.correction_links:
        for submission_id in link.correction_submission_ids:
            ordered.setdefault(submission_id, None)
    return tuple(ordered)


def _json_document(payload: object) -> bytes:
    return (
        json.dumps(
            payload,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        + "\n"
    ).encode("utf-8")


def _validated_root(root: Path) -> Path:
    try:
        if root.is_symlink():
            raise HandoffIntegrityError("handoff root cannot be a link")
        resolved = root.resolve(strict=True)
    except HandoffIntegrityError:
        raise
    except OSError as error:
        raise HandoffIntegrityError(f"could not resolve handoff root: {error}") from error
    if not resolved.is_dir():
        raise HandoffIntegrityError("handoff root must be a directory")
    return resolved


def _validate_source_path(spec: HandoffFileSpec) -> PurePosixPath:
    if "\\" in spec.path:
        raise HandoffIntegrityError(
            f"handoff path must be a safe relative path: {spec.path}"
        )
    relative = PurePosixPath(spec.path)
    role_root, suffix = _ROLE_ROOTS[spec.role]
    if (
        relative.is_absolute()
        or not relative.parts
        or ".." in relative.parts
        or "." in relative.parts
        or relative.as_posix() != spec.path
        or len(relative.parts) < 2
        or relative.parts[0] != role_root
        or relative.suffix.lower() != suffix
    ):
        raise HandoffIntegrityError(
            f"handoff path must be a safe relative path for {spec.role}: {spec.path}"
        )
    return relative


def _validate_endpoint(spec: HandoffFileSpec) -> None:
    parsed = urlsplit(spec.endpoint)
    if (
        parsed.scheme != "https"
        or parsed.hostname != "opendart.fss.or.kr"
        or parsed.username is not None
        or parsed.password is not None
        or not parsed.path.startswith("/api/")
        or parsed.query
        or parsed.fragment
    ):
        raise HandoffValidationError(
            f"handoff endpoint must be an official OpenDART HTTPS API: {spec.path}"
        )


def _inventory_source_files(root: Path) -> set[str]:
    inventory: set[str] = set()
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            entries = list(directory.iterdir())
        except OSError as error:
            raise HandoffIntegrityError(
                f"could not inspect handoff directory: {error}"
            ) from error
        for entry in entries:
            if entry == root / "handoff-manifest.yaml":
                continue
            if entry.is_symlink():
                raise HandoffIntegrityError(
                    "handoff source cannot contain a link: "
                    + entry.relative_to(root).as_posix()
                )
            try:
                resolved = entry.resolve(strict=True)
            except OSError as error:
                raise HandoffIntegrityError(
                    f"could not resolve handoff entry: {error}"
                ) from error
            if root not in resolved.parents:
                raise HandoffIntegrityError("handoff source path escapes root")
            if entry.is_dir():
                pending.append(entry)
            elif entry.is_file():
                try:
                    metadata = entry.stat(follow_symlinks=False)
                except OSError as error:
                    raise HandoffIntegrityError(
                        f"could not inspect handoff file: {error}"
                    ) from error
                if metadata.st_nlink != 1:
                    raise HandoffIntegrityError(
                        "handoff source cannot contain a hard link: "
                        + entry.relative_to(root).as_posix()
                    )
                inventory.add(entry.relative_to(root).as_posix())
            else:
                raise HandoffIntegrityError(
                    "handoff source must contain only regular files and directories"
                )
    return inventory


def _read_regular_unlinked(path: Path, root: Path) -> bytes:
    if path.is_symlink():
        raise HandoffIntegrityError(
            f"handoff source cannot contain a link: {path.name}"
        )
    try:
        resolved = path.resolve(strict=True)
        if resolved != root and root not in resolved.parents:
            raise HandoffIntegrityError("handoff source path escapes root")
        metadata = path.stat(follow_symlinks=False)
        if not path.is_file():
            raise HandoffIntegrityError(
                f"handoff source is not a regular file: {path.name}"
            )
        if metadata.st_nlink != 1:
            raise HandoffIntegrityError(
                f"handoff source cannot contain a hard link: {path.name}"
            )
        with path.open("rb") as source:
            return source.read()
    except HandoffIntegrityError:
        raise
    except OSError as error:
        raise HandoffIntegrityError(
            f"could not read handoff source {path.name}: {error}"
        ) from error
