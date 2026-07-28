"""Conditional, fail-open Document AI extraction for Replay cases.

This module is the only Document AI HTTP boundary.  Its cache contains the
validated internal extraction contract rather than provider-specific HTML,
OCR, or table layout.
"""

from __future__ import annotations

import hashlib
import html
import json
import math
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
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
    network_capable: bool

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
            extraction = DocumentExtraction.model_validate_json(
                json.dumps(candidate, ensure_ascii=False, allow_nan=False)
            )
        except ValidationError as error:
            raise DocumentExtractionError("document provider payload violates contract") from error
    else:
        raise DocumentExtractionError("document provider returned an unsupported type")
    try:
        changed_fields = [
            _coerce_changed_field(item)
            for item in extraction.changed_fields
        ]
        field_paths = [item.field for item in changed_fields]
        if len(field_paths) != len(set(field_paths)):
            raise DocumentExtractionError(
                "document changed fields must use unique canonical paths"
            )
        return extraction.model_copy(
            update={"changed_fields": changed_fields}
        )
    except (TypeError, ValueError, ValidationError) as error:
        if isinstance(error, DocumentExtractionError):
            raise
        raise DocumentExtractionError("document extraction field is invalid") from error


_JSON_FENCE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.IGNORECASE | re.DOTALL)
_HTML_TAG = re.compile(r"<[^>]+>")
_HEADER_ALIASES = {
    "field": "field",
    "항목": "field",
    "변경항목": "field",
    "정정항목": "field",
    "before": "before",
    "변경전": "before",
    "정정전": "before",
    "after": "after",
    "변경후": "after",
    "정정후": "after",
    "evidence_text": "evidence_text",
    "근거": "evidence_text",
    "근거문구": "evidence_text",
    "source_page": "source_page",
    "페이지": "source_page",
    "source_section": "source_section",
    "구간": "source_section",
    "섹션": "source_section",
}
_FIELD_ALIASES = {
    "납입일": "payment_date",
    "만기일": "maturity_date",
    "발행금액": "amount_krw",
    "사채의권면총액": "amount_krw",
    "전환가액": "conversion_price_krw",
    "표면이자율": "coupon_rate_pct",
    "만기이자율": "maturity_rate_pct",
    "풋옵션": "put_option",
    "콜옵션": "call_option",
    "상환방법": "repayment_method",
}


class _HtmlTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tr":
            self._row = []
        elif tag in {"td", "th"} and self._row is not None:
            self._cell = []

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._cell is not None and self._row is not None:
            self._row.append("".join(self._cell).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None


def _json_objects(text: str) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for match in _JSON_FENCE.finditer(text):
        try:
            value = json.loads(match.group(1))
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            candidates.append(value)
    decoder = json.JSONDecoder()
    for position, character in enumerate(text):
        if character != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[position:])
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            candidates.append(value)
    return candidates


def _table_candidate(text: str, page: int | None) -> dict[str, Any] | None:
    if "<table" not in text.lower():
        return None
    parser = _HtmlTableParser()
    parser.feed(text)
    if len(parser.rows) < 2:
        return None
    headers = [_HEADER_ALIASES.get(cell.strip().lower(), "") for cell in parser.rows[0]]
    if not {"field", "before", "after"}.issubset(headers):
        return None
    changes: list[dict[str, Any]] = []
    for row in parser.rows[1:]:
        mapped = {
            header: row[index].strip()
            for index, header in enumerate(headers)
            if header and index < len(row)
        }
        if not mapped.get("field"):
            continue
        mapped["field"] = _FIELD_ALIASES.get(mapped["field"], mapped["field"])
        source_page = mapped.get("source_page")
        if isinstance(source_page, str) and source_page.isdigit():
            mapped["source_page"] = int(source_page)
        elif page is not None:
            mapped["source_page"] = page
        else:
            mapped["source_page"] = None
        mapped["source_section"] = mapped.get("source_section") or None
        mapped["evidence_text"] = mapped.get("evidence_text") or None
        changes.append(mapped)
    return {"changed_fields": changes} if changes else None


def _canonical_provider_candidate(
    candidate: dict[str, Any], request: DocumentExtractionRequest, *, page: int | None = None
) -> dict[str, Any]:
    nested = candidate.get("extraction")
    if isinstance(nested, dict):
        candidate = nested
    provided_submission = candidate.get("submission_id")
    if provided_submission is not None and provided_submission != request.submission_id:
        raise DocumentExtractionError("provider submission_id does not match request")
    changed_fields = candidate.get("changed_fields")
    if not isinstance(changed_fields, list):
        raise DocumentExtractionError("provider content has no recognized correction fields")
    normalized_fields: list[dict[str, Any]] = []
    for raw in changed_fields:
        if not isinstance(raw, dict):
            raise DocumentExtractionError("provider changed field is not an object")
        item = dict(raw)
        item.setdefault("schema_version", "1.0")
        item.setdefault("evidence_text", None)
        item.setdefault("source_page", page)
        item.setdefault("source_section", None)
        field = item.get("field")
        if isinstance(field, str):
            item["field"] = _FIELD_ALIASES.get(field.strip(), field.strip())
        normalized_fields.append(item)
    return {
        "schema_version": "1.0",
        "submission_id": request.submission_id,
        "correction_reason": candidate.get("correction_reason"),
        "changed_fields": normalized_fields,
        "collateral_change": candidate.get("collateral_change"),
        "put_option_change": candidate.get("put_option_change"),
        "call_option_change": candidate.get("call_option_change"),
        "extraction_confidence": candidate.get("extraction_confidence"),
    }


def parse_upstage_document_response(
    payload: dict[str, Any],
    request: DocumentExtractionRequest,
    *,
    parser_version: str = "upstage-document-parse-v1",
) -> DocumentExtraction:
    """Parse the versioned Document Parse content/text/HTML/table envelope."""
    if parser_version != "upstage-document-parse-v1":
        raise DocumentExtractionError("unsupported Document Parse parser version")
    if not isinstance(payload, dict):
        raise DocumentExtractionError("Document Parse response must be an object")

    candidates: list[tuple[dict[str, Any], int | None]] = []
    if isinstance(payload.get("changed_fields"), list) or isinstance(payload.get("extraction"), dict):
        candidates.append((payload, None))
    for wrapper_name in ("result", "content"):
        wrapper = payload.get(wrapper_name)
        if isinstance(wrapper, dict) and (
            isinstance(wrapper.get("changed_fields"), list)
            or isinstance(wrapper.get("extraction"), dict)
        ):
            candidates.append((wrapper, None))

    fragments: list[tuple[str, int | None]] = []
    containers: list[dict[str, Any]] = [payload]
    for key in ("content", "result"):
        if isinstance(payload.get(key), dict):
            containers.append(payload[key])
    elements = payload.get("elements")
    if isinstance(elements, list):
        containers.extend(item for item in elements if isinstance(item, dict))
    for container in containers:
        raw_page = container.get("page", container.get("page_number"))
        page = raw_page if isinstance(raw_page, int) and not isinstance(raw_page, bool) else None
        for key in ("content", "text", "markdown", "html", "table"):
            value = container.get(key)
            if isinstance(value, str) and value.strip():
                fragments.append((value, page))

    for text, page in fragments:
        decoded = html.unescape(text)
        for candidate in _json_objects(decoded):
            if isinstance(candidate.get("changed_fields"), list) or isinstance(candidate.get("extraction"), dict):
                candidates.append((candidate, page))
        table = _table_candidate(decoded, page)
        if table is not None:
            candidates.append((table, page))
        plain = _HTML_TAG.sub(" ", decoded)
        if plain != decoded:
            for candidate in _json_objects(plain):
                if isinstance(candidate.get("changed_fields"), list):
                    candidates.append((candidate, page))

    last_error: Exception | None = None
    for candidate, page in candidates:
        try:
            canonical = _canonical_provider_candidate(candidate, request, page=page)
            return normalise_document_extraction(canonical)
        except (DocumentExtractionError, ValidationError, ValueError, TypeError) as error:
            last_error = error
    raise DocumentExtractionError("Document Parse content has no valid correction extraction") from last_error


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
    if request.mode is AiMode.FAKE and getattr(adapter, "network_capable", None) is not False:
        return _warning_result()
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
        cache_written = cache.write(
            request.case_id,
            "document_ai",
            key,
            extraction_schema_version,
            adapter_version,
            candidate,
            json_schema=schema,
        )
        result = validate_document_extraction(
            candidate, request, structured_snapshot, source="live"
        )
        if not cache_written:
            result = result.model_copy(
                update={
                    "warning_codes": list(
                        dict.fromkeys([*result.warning_codes, WarningCode.AI_CACHE_INVALID])
                    )
                }
            )
        return result
    except (DocumentExtractionError, ValidationError, JsonSchemaValidationError, OSError, requests.RequestException):
        if request.mode is AiMode.PREFER_LIVE:
            hit = cached()
            if hit is not None:
                return hit
        return _warning_result()


class UpstageDocumentExtractor:
    """Injected-session Upstage Document Parse adapter; no Solar dependency exists here."""

    adapter_version = "upstage-document-parse-v1"
    network_capable = True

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
                provider_payload = response.json()
                if not isinstance(provider_payload, dict):
                    raise DocumentExtractionError("Document Parse response must be an object")
                return parse_upstage_document_response(
                    provider_payload,
                    request,
                    parser_version=self.adapter_version,
                )
            except (requests.RequestException, ValueError, TypeError) as error:
                last_error = error
        # Never include the provider body, document content, or bearer token.
        raise DocumentExtractionError("Document AI request failed") from last_error
