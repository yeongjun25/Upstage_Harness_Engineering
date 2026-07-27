"""Conditional, fail-open Document AI extraction for Replay cases.

This module is the only Document AI HTTP boundary.  Its cache contains the
validated internal extraction contract rather than provider-specific HTML,
OCR, or table layout.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Protocol

import requests
from jsonschema import ValidationError as JsonSchemaValidationError
from jsonschema import validate as validate_json_schema
from pydantic import ValidationError

from .ai_cache import ValidatedJsonCache
from .schemas import (
    DATE_CHANGE_FIELDS,
    F5_CANONICAL_PATHS,
    NUMERIC_CHANGE_FIELDS,
    AiMode,
    CBSubmissionSnapshot,
    ConflictCandidate,
    DocumentChangedField,
    DocumentExtraction,
    DocumentExtractionRequest,
    DocumentExtractionResult,
    SourceLocation,
    StructuredDocumentConflict,
    WarningCode,
)


class DocumentExtractionError(ValueError):
    """A provider or contract failure that must fail open into structured data."""


class DocumentExtractor(Protocol):
    adapter_version: str

    def extract(self, request: DocumentExtractionRequest) -> DocumentExtraction | dict[str, Any]: ...


def document_cache_key(
    document_bytes: bytes, schema_version: str, adapter_version: str
) -> str:
    """Hash precisely the extraction inputs that invalidate a Document cache."""
    digest = hashlib.sha256()
    digest.update(document_bytes)
    digest.update(schema_version.encode("utf-8"))
    digest.update(adapter_version.encode("utf-8"))
    return digest.hexdigest()


def _document_schema() -> dict[str, Any]:
    schema_path = Path(__file__).resolve().parents[2] / "assets" / "document-extract-schema.json"
    return json.loads(schema_path.read_text(encoding="utf-8"))


def _document_bytes(request: DocumentExtractionRequest) -> bytes | None:
    if request.document_bytes is not None:
        return request.document_bytes
    if request.document_path is None:
        return None
    try:
        return Path(request.document_path).read_bytes()
    except OSError:
        return None


def _warning_result(
    warnings: tuple[WarningCode, ...] | list[WarningCode] = (),
) -> DocumentExtractionResult:
    deduplicated = list(dict.fromkeys([*warnings, WarningCode.DOCUMENT_EXTRACTION_UNAVAILABLE]))
    return DocumentExtractionResult(
        extraction=None,
        usable_changes=False,
        warning_codes=deduplicated,
        source="unavailable",
    )


def _path_value(snapshot: CBSubmissionSnapshot, path: str) -> Any:
    value: Any = snapshot
    for component in path.split("."):
        value = getattr(value, component)
    return value


def _json_value(value: Any) -> Any:
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    return value


def _coerce_changed_field(changed: DocumentChangedField) -> DocumentChangedField:
    if changed.field not in F5_CANONICAL_PATHS:
        raise DocumentExtractionError("document field is not a canonical F5 path")
    if changed.before == changed.after:
        raise DocumentExtractionError("document change must alter the value")
    if changed.source_page is None and not (changed.source_section and changed.source_section.strip()):
        raise DocumentExtractionError("document change requires page or section")
    before, after = changed.before, changed.after
    if changed.field in DATE_CHANGE_FIELDS:
        before = _parse_date(before)
        after = _parse_date(after)
    elif changed.field in NUMERIC_CHANGE_FIELDS:
        before = _parse_number(before)
        after = _parse_number(after)
    if before == after:
        raise DocumentExtractionError("typed document change must alter the value")
    return changed.model_copy(update={"before": before, "after": after})


def _parse_date(value: Any) -> Any:
    if value is None or isinstance(value, date):
        return value
    if not isinstance(value, str):
        raise DocumentExtractionError("document date must be ISO-8601")
    try:
        return date.fromisoformat(value)
    except ValueError as error:
        raise DocumentExtractionError("document date must be ISO-8601") from error


def _parse_number(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, bool):
        raise DocumentExtractionError("document numeric value cannot be boolean")
    if isinstance(value, (int, Decimal)):
        parsed = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise DocumentExtractionError("document numeric value must be finite")
        parsed = Decimal(str(value))
    elif isinstance(value, str):
        try:
            parsed = Decimal(value)
        except InvalidOperation as error:
            raise DocumentExtractionError("document numeric value is invalid") from error
    else:
        raise DocumentExtractionError("document numeric value is invalid")
    if not parsed.is_finite():
        raise DocumentExtractionError("document numeric value must be finite")
    return parsed


def normalise_document_extraction(value: DocumentExtraction | dict[str, Any]) -> DocumentExtraction:
    """Convert a versioned provider payload into the strict internal contract."""
    if isinstance(value, DocumentExtraction):
        extraction = value
    elif isinstance(value, dict):
        # Some document providers wrap the parsed object.  Only this small
        # versioned parser knows that shape; raw provider output is never cached.
        candidate: Any = value.get("extraction", value.get("result", value))
        if not isinstance(candidate, dict):
            raise DocumentExtractionError("document provider payload is not an object")
        try:
            extraction = DocumentExtraction.model_validate(candidate)
        except ValidationError as error:
            raise DocumentExtractionError("document provider payload violates contract") from error
    else:
        raise DocumentExtractionError("document provider returned an unsupported type")
    try:
        return extraction.model_copy(
            update={"changed_fields": [_coerce_changed_field(item) for item in extraction.changed_fields]}
        )
    except (TypeError, ValueError, ValidationError) as error:
        if isinstance(error, DocumentExtractionError):
            raise
        raise DocumentExtractionError("document extraction field is invalid") from error


def validate_document_extraction(
    extraction: DocumentExtraction | dict[str, Any],
    request: DocumentExtractionRequest,
    structured_snapshot: CBSubmissionSnapshot | None = None,
    *,
    source: str = "live",
) -> DocumentExtractionResult:
    """Validate cross-version and structured-data consistency without adoption."""
    try:
        normalized = normalise_document_extraction(extraction)
    except DocumentExtractionError:
        return _warning_result()
    if normalized.submission_id != request.submission_id:
        return _warning_result()
    snapshot = structured_snapshot or request.structured_snapshot
    conflicts: list[StructuredDocumentConflict] = []
    if snapshot is not None:
        for changed in normalized.changed_fields:
            if snapshot.field_presence.get(changed.field, False):
                structured_value = _path_value(snapshot, changed.field)
                if structured_value != changed.after:
                    document_source = SourceLocation(
                        source_type="document_ai",
                        source_submission_id=request.submission_id,
                        page=changed.source_page,
                        section=changed.source_section,
                    )
                    structured_source = snapshot.sources.get(changed.field)
                    if structured_source is None:
                        # A valid snapshot cannot normally reach this branch, but
                        # retain fail-open behaviour for incomplete replay input.
                        return _warning_result()
                    conflicts.append(
                        StructuredDocumentConflict(
                            field_path=changed.field,
                            structured_candidate=ConflictCandidate(
                                value=_json_value(structured_value), source=structured_source
                            ),
                            document_candidate=ConflictCandidate(
                                value=_json_value(changed.after), source=document_source
                            ),
                        )
                    )
    warnings: list[WarningCode] = []
    if conflicts:
        warnings.append(WarningCode.STRUCTURED_DOCUMENT_CONFLICT)
    return DocumentExtractionResult(
        extraction=normalized,
        usable_changes=bool(normalized.changed_fields) and not conflicts,
        warning_codes=warnings,
        source=source,  # constrained by the result model
        conflicts=conflicts,
    )


def extract_with_cache(
    request: DocumentExtractionRequest,
    adapter: DocumentExtractor,
    cache: ValidatedJsonCache,
    structured_snapshot: CBSubmissionSnapshot | None = None,
    *,
    extraction_schema_version: str = "1.0",
) -> DocumentExtractionResult:
    """Apply Replay mode policy and keep an unavailable document non-fatal."""
    if not request.call_required:
        return DocumentExtractionResult(
            extraction=None, usable_changes=False, warning_codes=[], source="not_required"
        )
    document_bytes = _document_bytes(request)
    if document_bytes is None:
        return _warning_result()
    adapter_version = adapter.adapter_version
    key = document_cache_key(document_bytes, extraction_schema_version, adapter_version)
    schema = _document_schema()

    def cached() -> DocumentExtractionResult | None:
        lookup = cache.read(
            request.case_id,
            "document_ai",
            key,
            extraction_schema_version,
            adapter_version,
            DocumentExtraction,
            json_schema=schema,
            expected_submission_id=request.submission_id,
        )
        if lookup.payload is None:
            if lookup.warning_codes:
                return _warning_result(lookup.warning_codes)
            return None
        result = validate_document_extraction(
            lookup.payload, request, structured_snapshot, source="cache"
        )
        if result.source == "unavailable":
            return _warning_result((WarningCode.AI_CACHE_INVALID,))
        return result

    if request.mode is AiMode.OFFLINE:
        hit = cached()
        return hit if hit is not None else _warning_result()

    try:
        candidate = normalise_document_extraction(adapter.extract(request))
        if candidate.submission_id != request.submission_id:
            raise DocumentExtractionError("document response submission does not match request")
        # JSON Schema applies to the canonical internal JSON, not provider layout.
        validate_json_schema(instance=candidate.model_dump(mode="json"), schema=schema)
        cache.write(
            request.case_id,
            "document_ai",
            key,
            extraction_schema_version,
            adapter_version,
            candidate,
            json_schema=schema,
        )
        return validate_document_extraction(candidate, request, structured_snapshot, source="live")
    except (DocumentExtractionError, ValidationError, JsonSchemaValidationError, OSError, requests.RequestException):
        if request.mode is AiMode.PREFER_LIVE:
            hit = cached()
            if hit is not None:
                return hit
        return _warning_result()


class UpstageDocumentExtractor:
    """Injected-session Upstage Document Parse adapter; no Solar dependency exists here."""

    adapter_version = "upstage-document-parse-v1"

    def __init__(
        self,
        *,
        endpoint: str = "https://api.upstage.ai/v1/document-digitization",
        api_key: str | None = None,
        session: requests.Session | Any | None = None,
        timeout_seconds: int = 30,
        max_attempts: int = 3,
    ) -> None:
        self.endpoint = endpoint
        self.api_key = api_key
        self.session = session or requests.Session()
        self.timeout_seconds = timeout_seconds
        self.max_attempts = max(1, min(max_attempts, 3))

    def extract(self, request: DocumentExtractionRequest) -> DocumentExtraction:
        if not self.api_key:
            raise DocumentExtractionError("Document AI credential is unavailable")
        document_bytes = _document_bytes(request)
        if document_bytes is None:
            raise DocumentExtractionError("Document bytes are unavailable")
        last_error: Exception | None = None
        for _ in range(self.max_attempts):
            try:
                response = self.session.post(
                    self.endpoint,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    files={"document": ("document.bin", document_bytes, "application/octet-stream")},
                    data={
                        "ocr": "force",
                        "base64_encoding": json.dumps(["table"]),
                        "model": "document-parse",
                    },
                    timeout=self.timeout_seconds,
                )
                response.raise_for_status()
                return normalise_document_extraction(response.json())
            except (requests.RequestException, ValueError, TypeError) as error:
                last_error = error
        # Never include the provider body, document content, or bearer token.
        raise DocumentExtractionError("Document AI request failed") from last_error
