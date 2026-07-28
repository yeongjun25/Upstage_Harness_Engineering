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
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Protocol

import requests
from jsonschema import ValidationError as JsonSchemaValidationError
from jsonschema import validate as validate_json_schema
from pydantic import ValidationError

from .ai_cache import ValidatedJsonCache
from .document_source import DocumentSourceError, prepare_opendart_document
from .schemas import (
    DATE_CHANGE_FIELDS,
    F5_CANONICAL_PATHS,
    NUMERIC_CHANGE_FIELDS,
    AiMode,
    CBSubmissionSnapshot,
    ConflictCandidate,
    DocumentChangedField,
    DocumentExtraction,
    DocumentOriginalReference,
    DocumentExtractionRequest,
    DocumentExtractionResult,
    DocumentSnapshotField,
    SourceLocation,
    StructuredDocumentConflict,
    WarningCode,
)


class DocumentExtractionError(ValueError):
    """A provider or contract failure that must fail open into structured data."""


def original_reference_matches_receipt(
    first_submission_date: date,
    receipt_date: date,
) -> bool:
    """Accept DART publication on the filing date or the following day only."""
    return first_submission_date in {
        receipt_date,
        receipt_date - timedelta(days=1),
    }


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


def _coerce_snapshot_field(
    snapshot: DocumentSnapshotField,
) -> DocumentSnapshotField:
    if snapshot.field not in F5_CANONICAL_PATHS:
        raise DocumentExtractionError(
            "document snapshot field is not a canonical F5 path"
        )
    value = snapshot.value
    if snapshot.field in DATE_CHANGE_FIELDS:
        value = _parse_date(value)
    elif snapshot.field in NUMERIC_CHANGE_FIELDS:
        value = _parse_number(value)
    if value is None:
        raise DocumentExtractionError(
            "document snapshot field cannot have a null value"
        )
    return snapshot.model_copy(update={"value": value})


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
        cleaned = value.strip().replace(",", "")
        if cleaned.endswith("%"):
            cleaned = cleaned[:-1].strip()
        try:
            parsed = Decimal(cleaned)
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
        snapshot_fields = tuple(
            _coerce_snapshot_field(item)
            for item in extraction.snapshot_fields
        )
        field_paths = [item.field for item in changed_fields]
        if len(field_paths) != len(set(field_paths)):
            raise DocumentExtractionError(
                "document changed fields must use unique canonical paths"
            )
        snapshot_paths = [item.field for item in snapshot_fields]
        if len(snapshot_paths) != len(set(snapshot_paths)):
            raise DocumentExtractionError(
                "document snapshot fields must use unique canonical paths"
            )
        return extraction.model_copy(
            update={
                "changed_fields": changed_fields,
                "snapshot_fields": snapshot_fields,
            }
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
    "value": "value",
    "값": "value",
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
    "회차": "bond_round",
    "사채의종류": "bond_kind",
    "사채의 종류": "bond_kind",
    "이사회결의일": "board_decision_date",
    "이사회결의일(결정일)": "board_decision_date",
    "납입일": "payment_date",
    "만기일": "maturity_date",
    "사채만기일": "maturity_date",
    "전환청구기간시작일": "conversion_start_date",
    "전환청구기간종료일": "conversion_end_date",
    "발행금액": "amount_krw",
    "사채의 권면(전자등록)총액": "amount_krw",
    "사채의 권면(전자등록)총액 (원)": "amount_krw",
    "사채의권면(전자등록)총액(원)": "amount_krw",
    "사채의권면총액": "amount_krw",
    "사채의권면총액(원)": "amount_krw",
    "전환가액": "conversion_price_krw",
    "전환가액(원/주)": "conversion_price_krw",
    "표면이자율": "coupon_rate_pct",
    "표면이자율(%)": "coupon_rate_pct",
    "만기이자율": "maturity_rate_pct",
    "만기이자율(%)": "maturity_rate_pct",
    "시설자금(원)": "use_of_proceeds.facility_krw",
    "영업양수자금(원)": "use_of_proceeds.business_acquisition_krw",
    "운영자금(원)": "use_of_proceeds.operating_krw",
    "채무상환자금(원)": "use_of_proceeds.debt_repayment_krw",
    "타법인증권취득자금(원)": (
        "use_of_proceeds.other_securities_acquisition_krw"
    ),
    "기타자금(원)": "use_of_proceeds.other_krw",
    "풋옵션": "put_option",
    "콜옵션": "call_option",
    "옵션에관한사항": "put_option",
    "상환방법": "repayment_method",
    "원금상환방법": "repayment_method",
    "담보제공에관한사항": "collateral.collateral_type",
}
_ORIGINAL_REFERENCE_ALIASES = frozenset(
    {
        "최초제출일",
        "정정대상공시서류의최초제출일",
        "정정대상 공시서류의 최초제출일",
    }
)
_TEXT_SNAPSHOT_FIELDS = frozenset(
    {
        "bond_kind",
        "counterparty_entity",
        "repayment_method",
        "put_option",
        "call_option",
        "collateral.collateral_type",
        "collateral.provider",
        "collateral.beneficiary",
        "collateral.release_condition",
        "collateral.change_reason",
    }
)
_KOREAN_DATE = re.compile(
    r"(?P<year>[0-9]{4})\s*년\s*"
    r"(?P<month>[0-9]{1,2})\s*월\s*"
    r"(?P<day>[0-9]{1,2})\s*일"
)
_SOURCE_WINDOW_BREAK = re.compile(
    r"(?:-\s*){2,}source\s+window(?:\s*-\s*){2,}",
    re.IGNORECASE,
)
_TEXT_SEQUENCE_HEADING_BREAK = re.compile(
    r"(?:전\s*환\s*에\s*따\s*라\s*발\s*행\s*할\s*주\s*식|"
    r"특\s*정\s*인\s*에\s*대\s*한\s*대\s*상\s*자\s*별\s*"
    r"사\s*채\s*발\s*행\s*내\s*역)"
)


def _header_role(cell: str) -> str:
    normalized = cell.strip().lower()
    # Document Parse can render a vertical rule as an isolated OCR "I".
    normalized = re.sub(r"(?<![a-z])i(?![a-z])", "", normalized)
    normalized = re.sub(r"[\s|/·:：]+", "", normalized)
    return _HEADER_ALIASES.get(normalized, "")


class _HtmlTableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._table: list[list[str]] | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "table":
            self._table = []
        elif tag == "tr" and self._table is not None:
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
            if self._row and self._table is not None:
                self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            if self._table:
                self.tables.append(self._table)
            self._table = None


class _HtmlParagraphParser(HTMLParser):
    _BLOCK_TAGS = frozenset(
        {
            "p",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "td",
            "th",
            "footer",
        }
    )

    def __init__(self) -> None:
        super().__init__()
        self.blocks: list[tuple[str, str]] = []
        self._parts: list[str] | None = None
        self._block_tag: str | None = None

    def handle_starttag(
        self,
        tag: str,
        attrs: list[tuple[str, str | None]],
    ) -> None:
        if tag in self._BLOCK_TAGS:
            self._parts = []
            self._block_tag = tag
        elif tag == "br" and self._parts is not None:
            self._flush()

    def handle_data(self, data: str) -> None:
        if self._parts is not None:
            self._parts.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag in self._BLOCK_TAGS and self._parts is not None:
            self._flush()
            self._parts = None
            self._block_tag = None

    def _flush(self) -> None:
        assert self._parts is not None
        text = " ".join("".join(self._parts).split())
        if text and self._block_tag is not None:
            self.blocks.append((self._block_tag, text))
        self._parts = []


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


def _table_candidate_from_rows(
    rows: list[list[str]],
    page: int | None,
    section: str | None = None,
) -> dict[str, Any] | None:
    if len(rows) < 2:
        return None
    headers = [_header_role(cell) for cell in rows[0]]
    if not {"field", "before", "after"}.issubset(headers):
        if {"before", "after"} & set(headers):
            raise DocumentExtractionError(
                "document change table has incomplete canonical headers"
            )
        return None
    changes: list[dict[str, Any]] = []
    for row in rows[1:]:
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
        mapped["source_section"] = mapped.get("source_section") or section
        mapped["evidence_text"] = mapped.get("evidence_text") or None
        changes.append(mapped)
    if not changes:
        raise DocumentExtractionError(
            "document change table has no canonical rows"
        )
    return {"changed_fields": changes}


def _markup_tables(text: str) -> list[list[list[str]]]:
    if "<table" in text.lower():
        parser = _HtmlTableParser()
        parser.feed(text)
        if parser.tables:
            return parser.tables
    rows: list[list[str]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or stripped.count("|") < 2:
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if cells and not all(
            re.fullmatch(r":?-{3,}:?", cell.replace(" ", ""))
            for cell in cells
        ):
            rows.append(cells)
    return [rows] if rows else []


def _snapshot_candidate_from_rows(
    rows: list[list[str]],
    page: int | None,
    section: str | None = None,
) -> dict[str, Any] | None:
    if not rows:
        return None
    headers = [_header_role(cell) for cell in rows[0]]
    has_header = {"field", "value"}.issubset(headers)
    data_rows = rows[1:] if has_header else rows
    snapshot_fields: list[dict[str, Any]] = []
    original_reference: dict[str, Any] | None = None
    for row in data_rows:
        if has_header:
            mapped = {
                header: row[index].strip()
                for index, header in enumerate(headers)
                if header and index < len(row)
            }
        elif len(row) >= 2:
            mapped = {
                "field": row[0].strip(),
                "value": row[1].strip(),
                "evidence_text": row[2].strip() if len(row) > 2 else "",
                "source_section": row[3].strip() if len(row) > 3 else "",
            }
        else:
            continue
        raw_label = mapped.get("field")
        raw_value = mapped.get("value")
        if not raw_label or not raw_value:
            continue
        compact_label = re.sub(r"\s+", "", raw_label)
        evidence = mapped.get("evidence_text") or " | ".join(row)
        source_section = mapped.get("source_section") or section
        source_page = mapped.get("source_page")
        if isinstance(source_page, str) and source_page.isdigit():
            source_page = int(source_page)
        elif not isinstance(source_page, int) or isinstance(source_page, bool):
            source_page = page
        if raw_label in _ORIGINAL_REFERENCE_ALIASES or compact_label in {
            re.sub(r"\s+", "", item)
            for item in _ORIGINAL_REFERENCE_ALIASES
        }:
            normalized_reference = _paragraph_value(raw_value, None)
            original_reference = {
                "schema_version": "1.0",
                "first_submission_date": (
                    normalized_reference or raw_value
                ),
                "evidence_text": evidence,
                "source_page": source_page,
                "source_section": source_section,
            }
            continue
        canonical_field = _FIELD_ALIASES.get(
            raw_label,
            _FIELD_ALIASES.get(compact_label),
        )
        if canonical_field is None:
            continue
        normalized_value = _paragraph_value(raw_value, canonical_field)
        snapshot_fields.append(
            {
                "schema_version": "1.0",
                "field": canonical_field,
                "value": normalized_value or raw_value,
                "evidence_text": evidence,
                "source_page": source_page,
                "source_section": source_section,
            }
        )
    if not snapshot_fields and original_reference is None:
        return None
    return {
        "snapshot_fields": snapshot_fields,
        "original_reference": original_reference,
    }


def _table_fragment_candidates(
    text: str,
    page: int | None,
    section: str | None,
    *,
    include_snapshots: bool,
) -> tuple[list[dict[str, Any]], bool]:
    candidates: list[dict[str, Any]] = []
    tables = _markup_tables(text)
    for rows in tables:
        changed = _table_candidate_from_rows(rows, page, section)
        if changed is not None:
            candidates.append(changed)
            continue
        if not include_snapshots:
            continue
        snapshot = _snapshot_candidate_from_rows(rows, page, section)
        if snapshot is not None:
            candidates.append(snapshot)
        blocks = [
            block
            for row in rows
            for cell in row
            for block in _provider_cell_blocks(cell)
        ]
        vertical = _blocks_snapshot_candidate(blocks, page, section)
        if vertical is not None:
            candidates.append(vertical)
    return candidates, bool(tables)


def _provider_cell_blocks(cell: str) -> list[str]:
    blocks: list[str] = []
    for pipe_segment in cell.split("|"):
        window_parts = _SOURCE_WINDOW_BREAK.split(pipe_segment)
        for index, part in enumerate(window_parts):
            normalized = " ".join(part.split())
            if normalized:
                blocks.append(normalized)
            if index + 1 < len(window_parts):
                blocks.append("--- source window ---")
    return blocks


def _paragraph_snapshot_candidate(
    text: str,
    page: int | None,
    section: str | None = None,
    *,
    skip_table_cells: bool = False,
) -> dict[str, Any] | None:
    parser = _HtmlParagraphParser()
    parser.feed(text)
    blocks = [
        block
        for tag, block in parser.blocks
        if not (skip_table_cells and tag in {"td", "th"})
    ]
    return _blocks_snapshot_candidate(blocks, page, section)


def _blocks_snapshot_candidate(
    blocks: list[str],
    page: int | None,
    section: str | None,
) -> dict[str, Any] | None:
    fields: dict[str, dict[str, Any]] = {}
    original_reference: dict[str, Any] | None = None
    for index, block in enumerate(blocks):
        field, is_original = _paragraph_label(block)
        if field is None and not is_original:
            continue
        value_source = block
        if field in _TEXT_SNAPSHOT_FIELDS:
            value = _paragraph_text_sequence(
                blocks,
                index,
                field,
            )
        else:
            value = _paragraph_value(block, field)
        if value is None and field not in _TEXT_SNAPSHOT_FIELDS:
            for candidate in blocks[index + 1 : index + 4]:
                if _is_source_window(candidate):
                    continue
                next_field, next_is_original = _paragraph_label(candidate)
                if next_field is not None or next_is_original:
                    break
                value = _paragraph_value(candidate, field)
                if value is not None:
                    value_source = candidate
                    break
        if value is None:
            continue
        evidence_value = value
        if field is not None:
            raw_scalar = _paragraph_scalar_text(value_source)
            if (
                raw_scalar is not None
                and _is_explicit_zero_allocation(raw_scalar, field)
            ):
                evidence_value = raw_scalar
        evidence = f"{block} | {evidence_value}"
        if is_original:
            original_reference = {
                "schema_version": "1.0",
                "first_submission_date": value,
                "evidence_text": evidence,
                "source_page": page,
                "source_section": section,
            }
            continue
        assert field is not None
        fields.setdefault(
            field,
            {
                "schema_version": "1.0",
                "field": field,
                "value": value,
                "evidence_text": evidence,
                "source_page": page,
                "source_section": section,
            },
        )
    for metadata_field in _counterparty_metadata_fields(
        blocks,
        page,
        section,
    ):
        fields.setdefault(metadata_field["field"], metadata_field)
    collateral_field = next(
        (
            item
            for path, item in fields.items()
            if path.startswith("collateral.") and path != "collateral.exists"
        ),
        None,
    )
    if collateral_field is not None and "collateral.exists" not in fields:
        collateral_exists = {
            "schema_version": "1.0",
            "field": "collateral.exists",
            "value": True,
            "evidence_text": collateral_field["evidence_text"],
            "source_page": collateral_field["source_page"],
            "source_section": collateral_field["source_section"],
        }
        ordered_fields: dict[str, dict[str, Any]] = {}
        for path, item in fields.items():
            if path.startswith("collateral.") and "collateral.exists" not in ordered_fields:
                ordered_fields["collateral.exists"] = collateral_exists
            ordered_fields[path] = item
        fields = ordered_fields
    if not fields and original_reference is None:
        return None
    return {
        "snapshot_fields": list(fields.values()),
        "original_reference": original_reference,
    }


def _paragraph_text_sequence(
    blocks: list[str],
    index: int,
    field: str,
) -> str | None:
    values: list[str] = []
    initial = _paragraph_value(blocks[index], field)
    if initial is not None:
        values.append(initial)
    for candidate in blocks[index + 1 : index + 25]:
        if _is_source_window(candidate):
            break
        next_field, next_is_original = _paragraph_label(candidate)
        if next_field is not None or next_is_original:
            break
        stop_after_candidate = False
        heading_match = _TEXT_SEQUENCE_HEADING_BREAK.search(candidate)
        if heading_match is not None:
            candidate = candidate[: heading_match.start()].rstrip(
                " \t|/·【["
            )
            stop_after_candidate = True
        stripped = candidate.strip(" \t|/·")
        if (
            not stripped
            or "signaldart source excerpt" in stripped.lower()
            or re.fullmatch(r"page\s+[0-9]+", stripped, re.IGNORECASE)
        ):
            if stop_after_candidate:
                break
            continue
        value = _paragraph_value(candidate, field)
        if value is not None:
            values.append(value)
        if stop_after_candidate:
            break
    return " ".join(values) or None


def _paragraph_label(text: str) -> tuple[str | None, bool]:
    label = re.sub(r"\s+I\s+", " | ", text)
    label = re.sub(r"^[\s|/·\-I]+", "", label)
    label = re.sub(r"^상기\s*", "", label)
    label = re.sub(
        r"^[0-9]+\s*(?:-\s*[0-9]+)?[.)]?\s*",
        "",
        label,
    )
    compact = re.sub(r"\s+", "", label)
    compact = re.split(r"[|:：]", compact, maxsplit=1)[0]
    original_aliases = {
        re.sub(r"\s+", "", alias)
        for alias in _ORIGINAL_REFERENCE_ALIASES
    }
    if compact in original_aliases:
        return None, True
    for alias, field in sorted(
        _FIELD_ALIASES.items(),
        key=lambda item: len(item[0]),
        reverse=True,
    ):
        compact_alias = re.sub(r"\s+", "", alias)
        if compact_alias == compact or (
            field == "collateral.collateral_type"
            and compact.startswith(compact_alias)
        ):
            return field, False
    return None, False


def _paragraph_value(text: str, field: str | None) -> str | None:
    if field in DATE_CHANGE_FIELDS or field is None:
        match = _KOREAN_DATE.search(text)
        if match is not None:
            return (
                f"{int(match.group('year')):04d}-"
                f"{int(match.group('month')):02d}-"
                f"{int(match.group('day')):02d}"
            )
        iso_match = re.search(r"\b[0-9]{4}-[0-9]{2}-[0-9]{2}\b", text)
        if iso_match is not None:
            return iso_match.group(0)
        dotted_match = re.search(
            r"\b(?P<year>[0-9]{4})\s*\.\s*"
            r"(?P<month>[0-9]{1,2})\s*\.\s*"
            r"(?P<day>[0-9]{1,2})\b",
            text,
        )
        if dotted_match is not None:
            return (
                f"{int(dotted_match.group('year')):04d}-"
                f"{int(dotted_match.group('month')):02d}-"
                f"{int(dotted_match.group('day')):02d}"
            )
        return None
    if field == "bond_round":
        inline_match = re.search(r"[|:：]\s*([0-9]+)\s*$", text)
        if inline_match is not None:
            return inline_match.group(1)
    if field in NUMERIC_CHANGE_FIELDS:
        raw_value = _paragraph_scalar_text(text)
        if raw_value is None:
            return None
        if _is_explicit_zero_allocation(raw_value, field):
            return "0"
        normalized = raw_value.replace(",", "").rstrip("%").strip()
        if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", normalized):
            return normalized
        return None
    if field in {
        "bond_kind",
        "counterparty_entity",
        "repayment_method",
        "put_option",
        "call_option",
        "collateral.collateral_type",
        "collateral.provider",
        "collateral.beneficiary",
        "collateral.release_condition",
        "collateral.change_reason",
    }:
        raw_value = _paragraph_scalar_text(text)
        if (
            field == "collateral.collateral_type"
            and raw_value is not None
            and "담보제공에관한사항참조"
            in re.sub(r"\s+", "", raw_value)
        ):
            return None
        if raw_value not in {None, "-"}:
            return raw_value
        return None
    if _paragraph_label(text) != (None, False):
        return None
    stripped = text.strip(" \t|/·")
    if field == "bond_round" and re.fullmatch(r"[0-9]+", stripped):
        return stripped
    return None


def _is_explicit_zero_allocation(raw_value: str, field: str) -> bool:
    """Interpret only a DART purpose-allocation dash as no allocated amount.

    This is not a generic missing-value fallback. The source dash remains in
    ``evidence_text``; dashes in every other field remain unparsed.
    """
    return raw_value == "-" and field.startswith("use_of_proceeds.")


def _paragraph_scalar_text(text: str) -> str | None:
    stripped = text.strip(" \t|/·")
    if not stripped:
        return None
    if _paragraph_label(text) != (None, False):
        without_leading_rule = re.sub(
            r"^[\s|/·\-I]+",
            "",
            text,
        )
        parts = re.split(
            r"[|:：]",
            without_leading_rule,
            maxsplit=1,
        )
        if len(parts) < 2:
            collateral_match = re.match(
                r"^(?:상기\s*)?"
                r"(?:[0-9]+\s*[.)]?\s*)?"
                r"담보제공에\s*관한\s*사항\s*(?P<value>.+)$",
                without_leading_rule,
                re.DOTALL,
            )
            if collateral_match is None:
                return None
            stripped = collateral_match.group("value").strip(
                " \t|/·"
            )
        else:
            stripped = parts[1].strip(" \t|/·")
    heading_match = _TEXT_SEQUENCE_HEADING_BREAK.search(stripped)
    if heading_match is not None:
        stripped = stripped[: heading_match.start()].rstrip(
            " \t|/·【["
        )
    return stripped or None


def _counterparty_metadata_fields(
    blocks: list[str],
    page: int | None,
    section: str | None,
) -> list[dict[str, Any]]:
    normalized = [
        re.sub(r"\s+", "", block.strip(" \t|/·"))
        for block in blocks
    ]
    for index, block in enumerate(normalized):
        if "최대주주(최대출자자)" not in block:
            continue
        stake_headers = [
            position
            for position in range(index + 1, min(index + 12, len(blocks)))
            if normalized[position] == "지분(%)"
        ]
        if len(stake_headers) < 3:
            continue
        values: list[str] = []
        for raw in blocks[stake_headers[2] + 1 :]:
            if _is_source_window(raw):
                break
            value = raw.strip(" \t|/·")
            if (
                not value
                or "signaldart source excerpt" in value.lower()
                or re.fullmatch(r"[0-9]{14}", value)
                or re.fullmatch(r"page\s+[0-9]+", value, re.IGNORECASE)
            ):
                continue
            values.append(value)
            if len(values) == 8:
                break
        if len(values) != 8:
            continue
        metadata_pairs = (
            ("representative_name", values[2]),
            ("representative_stake_pct", values[3]),
            ("executive_name", values[4]),
            ("executive_stake_pct", values[5]),
            ("max_shareholder_name", values[6]),
            ("max_shareholder_stake_pct", values[7]),
        )
        metadata = {
            key: value
            for key, value in metadata_pairs
            if value != "-"
        }
        evidence = (
            "최대주주(최대출자자) | "
            f"{values[6]} | {values[7]}"
        )
        return [
            {
                "schema_version": "1.0",
                "field": "counterparty_entity",
                "value": values[0],
                "evidence_text": evidence,
                "source_page": page,
                "source_section": section,
            },
            {
                "schema_version": "1.0",
                "field": "counterparty_metadata",
                "value": metadata,
                "evidence_text": evidence,
                "source_page": page,
                "source_section": section,
            },
        ]
    return []


def _is_source_window(text: str) -> bool:
    return "source window" in text.lower()


def _is_provider_candidate(candidate: dict[str, Any]) -> bool:
    return (
        isinstance(candidate.get("changed_fields"), list)
        or isinstance(candidate.get("snapshot_fields"), list)
        or isinstance(candidate.get("original_reference"), dict)
        or isinstance(candidate.get("extraction"), dict)
    )


def _canonical_provider_candidate(
    candidate: dict[str, Any],
    request: DocumentExtractionRequest,
    *,
    page: int | None = None,
    section: str | None = None,
) -> dict[str, Any]:
    nested = candidate.get("extraction")
    if isinstance(nested, dict):
        candidate = nested
    provided_submission = candidate.get("submission_id")
    if provided_submission is not None and provided_submission != request.submission_id:
        raise DocumentExtractionError("provider submission_id does not match request")
    changed_fields = candidate.get("changed_fields", [])
    if not isinstance(changed_fields, list):
        raise DocumentExtractionError("provider changed_fields must be a list")
    normalized_fields: list[dict[str, Any]] = []
    for raw in changed_fields:
        if not isinstance(raw, dict):
            raise DocumentExtractionError("provider changed field is not an object")
        item = dict(raw)
        item.setdefault("schema_version", "1.0")
        item.setdefault("evidence_text", None)
        item.setdefault("source_page", page)
        item.setdefault("source_section", section)
        field = item.get("field")
        if isinstance(field, str):
            item["field"] = _FIELD_ALIASES.get(field.strip(), field.strip())
        normalized_fields.append(item)
    snapshot_fields = candidate.get("snapshot_fields", [])
    if not isinstance(snapshot_fields, list):
        raise DocumentExtractionError("provider snapshot_fields must be a list")
    normalized_snapshots: list[dict[str, Any]] = []
    for raw in snapshot_fields:
        if not isinstance(raw, dict):
            raise DocumentExtractionError(
                "provider snapshot field is not an object"
            )
        item = dict(raw)
        item.setdefault("schema_version", "1.0")
        item.setdefault("source_page", page)
        item.setdefault("source_section", section)
        field = item.get("field")
        if isinstance(field, str):
            stripped = field.strip()
            item["field"] = _FIELD_ALIASES.get(
                stripped,
                _FIELD_ALIASES.get(re.sub(r"\s+", "", stripped), stripped),
            )
        value = item.get("value")
        if (
            item.get("field") in _TEXT_SNAPSHOT_FIELDS
            and isinstance(value, str)
        ):
            trimmed = _paragraph_scalar_text(value)
            if trimmed is not None:
                item["value"] = trimmed
        normalized_snapshots.append(item)
    original_reference = candidate.get("original_reference")
    if original_reference is not None:
        if not isinstance(original_reference, dict):
            raise DocumentExtractionError(
                "provider original_reference is not an object"
            )
        original_reference = dict(original_reference)
        original_reference.setdefault("schema_version", "1.0")
        original_reference.setdefault("source_page", page)
        original_reference.setdefault("source_section", section)
    return {
        "schema_version": "1.0",
        "submission_id": request.submission_id,
        "correction_reason": candidate.get("correction_reason"),
        "changed_fields": normalized_fields,
        "snapshot_fields": normalized_snapshots,
        "original_reference": original_reference,
        "collateral_change": candidate.get("collateral_change"),
        "put_option_change": candidate.get("put_option_change"),
        "call_option_change": candidate.get("call_option_change"),
        "extraction_confidence": candidate.get("extraction_confidence"),
    }


def _merge_document_extractions(
    extractions: list[DocumentExtraction],
    submission_id: str,
) -> DocumentExtraction:
    changed_fields: dict[str, DocumentChangedField] = {}
    snapshot_fields: dict[str, DocumentSnapshotField] = {}
    original_reference: DocumentOriginalReference | None = None
    scalar_fields: dict[str, Any] = {
        "correction_reason": None,
        "collateral_change": None,
        "put_option_change": None,
        "call_option_change": None,
        "extraction_confidence": None,
    }
    for extraction in extractions:
        for item in extraction.changed_fields:
            existing = changed_fields.get(item.field)
            if existing is not None and (
                existing.before != item.before or existing.after != item.after
            ):
                raise DocumentExtractionError(
                    f"conflicting provider changed field: {item.field}"
                )
            changed_fields.setdefault(item.field, item)
        for item in extraction.snapshot_fields:
            existing = snapshot_fields.get(item.field)
            if existing is not None and existing.value != item.value:
                raise DocumentExtractionError(
                    f"conflicting provider snapshot field: {item.field}"
                )
            snapshot_fields.setdefault(item.field, item)
        reference = extraction.original_reference
        if reference is not None:
            if (
                original_reference is not None
                and original_reference.first_submission_date
                != reference.first_submission_date
            ):
                raise DocumentExtractionError(
                    "conflicting provider original reference"
                )
            if original_reference is None:
                original_reference = reference
        for field in scalar_fields:
            value = getattr(extraction, field)
            existing = scalar_fields[field]
            if value is not None and existing is not None and value != existing:
                raise DocumentExtractionError(
                    f"conflicting provider extraction field: {field}"
                )
            if existing is None:
                scalar_fields[field] = value
    for field in changed_fields.keys() & snapshot_fields.keys():
        if changed_fields[field].after != snapshot_fields[field].value:
            raise DocumentExtractionError(
                f"conflicting provider current field: {field}"
            )
    return DocumentExtraction(
        submission_id=submission_id,
        changed_fields=list(changed_fields.values()),
        snapshot_fields=tuple(snapshot_fields.values()),
        original_reference=original_reference,
        **scalar_fields,
    )


def parse_upstage_document_response(
    payload: dict[str, Any],
    request: DocumentExtractionRequest,
    *,
    parser_version: str = "upstage-document-parse-v2",
) -> DocumentExtraction:
    """Parse the versioned Document Parse content/text/HTML/table envelope."""
    if parser_version not in {
        "upstage-document-parse-v1",
        "upstage-document-parse-v2",
    }:
        raise DocumentExtractionError("unsupported Document Parse parser version")
    if not isinstance(payload, dict):
        raise DocumentExtractionError("Document Parse response must be an object")

    candidates: list[tuple[dict[str, Any], int | None, str | None]] = []
    if _is_provider_candidate(payload):
        candidates.append((payload, None, "response"))
    for wrapper_name in ("result", "content"):
        wrapper = payload.get(wrapper_name)
        if isinstance(wrapper, dict) and (
            _is_provider_candidate(wrapper)
        ):
            candidates.append((wrapper, None, wrapper_name))

    fragments: list[tuple[str, int | None, str]] = []
    containers: list[tuple[dict[str, Any], str]] = [(payload, "response")]
    for key in ("content", "result"):
        if isinstance(payload.get(key), dict):
            containers.append((payload[key], key))
    elements = payload.get("elements")
    if isinstance(elements, list):
        containers.extend(
            (item, f"elements[{index}]")
            for index, item in enumerate(elements)
            if isinstance(item, dict)
        )
    for container, container_path in containers:
        raw_page = container.get("page", container.get("page_number"))
        page = raw_page if isinstance(raw_page, int) and not isinstance(raw_page, bool) else None
        for key in ("content", "text", "markdown", "html", "table"):
            value = container.get(key)
            if isinstance(value, str) and value.strip():
                fragments.append((value, page, f"{container_path}.{key}"))

    for text, page, section in fragments:
        decoded = html.unescape(text)
        for candidate in _json_objects(decoded):
            if _is_provider_candidate(candidate):
                candidates.append((candidate, page, section))
        table_candidates, has_tables = _table_fragment_candidates(
            decoded,
            page,
            section,
            include_snapshots=(
                parser_version == "upstage-document-parse-v2"
            ),
        )
        candidates.extend(
            (candidate, page, section)
            for candidate in table_candidates
        )
        if parser_version == "upstage-document-parse-v2":
            paragraph_snapshot = _paragraph_snapshot_candidate(
                decoded,
                page,
                section,
                skip_table_cells=has_tables,
            )
            if paragraph_snapshot is not None:
                candidates.append((paragraph_snapshot, page, section))
        plain = _HTML_TAG.sub(" ", decoded)
        if plain != decoded:
            for candidate in _json_objects(plain):
                if _is_provider_candidate(candidate):
                    candidates.append((candidate, page, section))

    parsed_candidates: list[DocumentExtraction] = []
    for candidate, page, section in candidates:
        try:
            canonical = _canonical_provider_candidate(
                candidate,
                request,
                page=page,
                section=section,
            )
            parsed_candidates.append(normalise_document_extraction(canonical))
        except (DocumentExtractionError, ValidationError, ValueError, TypeError) as error:
            raise DocumentExtractionError(
                "Document Parse candidate violates the canonical contract"
            ) from error
    if parsed_candidates:
        return _merge_document_extractions(
            parsed_candidates,
            request.submission_id,
        )
    raise DocumentExtractionError(
        "Document Parse content has no valid canonical extraction"
    )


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
    extraction_validator: Callable[[DocumentExtraction], None] | None = None,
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
        if extraction_validator is not None:
            extraction_validator(lookup.payload)
        result = validate_document_extraction(
            lookup.payload, request, structured_snapshot, source="cache"
        )
        if result.source == "unavailable":
            return _warning_result((WarningCode.AI_CACHE_INVALID,))
        return result

    hit = cached()
    if hit is not None:
        return hit
    if request.mode is AiMode.OFFLINE:
        return _warning_result()
    if (
        request.mode is AiMode.FAKE
        and getattr(adapter, "network_capable", None) is not False
    ):
        return _warning_result()

    try:
        candidate = normalise_document_extraction(adapter.extract(request))
        if candidate.submission_id != request.submission_id:
            raise DocumentExtractionError("document response submission does not match request")
        if extraction_validator is not None:
            extraction_validator(candidate)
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
    except (
        DocumentExtractionError,
        ValidationError,
        JsonSchemaValidationError,
        OSError,
        requests.RequestException,
    ):
        return _warning_result()


class UpstageDocumentExtractor:
    """Injected-session Upstage Document Parse adapter; no Solar dependency exists here."""

    adapter_version = "upstage-document-parse-v2"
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
        upload = (
            "document.bin",
            document_bytes,
            "application/octet-stream",
        )
        if document_bytes.startswith(b"PK\x03\x04"):
            try:
                prepared = prepare_opendart_document(
                    document_bytes,
                    request.submission_id,
                )
            except DocumentSourceError as error:
                raise DocumentExtractionError(
                    "OpenDART document archive is unavailable"
                ) from error
            upload = (
                prepared.filename,
                prepared.content,
                prepared.media_type,
            )
        last_error: Exception | None = None
        for _ in range(self.max_attempts):
            try:
                response = self.session.post(
                    self.endpoint,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    files={"document": upload},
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
