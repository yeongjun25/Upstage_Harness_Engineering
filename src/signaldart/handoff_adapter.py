"""Offline adapter for checksum-bound teammate OpenDART handoff bundles."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path, PurePosixPath
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import ValidationError, model_validator

from .schemas import (
    AnalysisScope,
    CorpCode,
    FinancialStatementDivision,
    ReplayStage,
    ReportCode,
    StrictModel,
    SubmissionId,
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
