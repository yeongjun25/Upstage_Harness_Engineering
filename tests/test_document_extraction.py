from __future__ import annotations

from datetime import date
from pathlib import Path

from signaldart.ai_cache import ValidatedJsonCache
from signaldart.document_ai import extract_with_cache, validate_document_extraction
from signaldart.schemas import (
    AiMode,
    ConfidenceLevel,
    DocumentChangedField,
    DocumentExtraction,
    DocumentExtractionRequest,
)
from tests.factories import snapshot_factory


class FakeExtractor:
    adapter_version = "fake-document-v1"

    def __init__(self, response: object | Exception) -> None:
        self.response = response
        self.call_count = 0

    def extract(self, request: DocumentExtractionRequest) -> object:
        self.call_count += 1
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


def request_factory(
    *, mode: AiMode = AiMode.FAKE, call_required: bool = True, document_bytes: bytes | None = b"doc"
) -> DocumentExtractionRequest:
    return DocumentExtractionRequest(
        case_id="case-a",
        mode=mode,
        submission_id="20260710000002",
        document_bytes=document_bytes,
        call_required=call_required,
    )


def extraction_factory(*, field: str = "payment_date", after: object = "2026-10-01") -> DocumentExtraction:
    return DocumentExtraction(
        submission_id="20260710000002",
        changed_fields=[
            DocumentChangedField(
                field=field,
                before="2026-09-01",
                after=after,
                evidence_text="payment date changed",
                source_page=1,
            )
        ],
        extraction_confidence=ConfidenceLevel.HIGH,
    )


def test_structured_data_sufficient_skips_document_ai(tmp_path: Path) -> None:
    adapter = FakeExtractor(extraction_factory())
    result = extract_with_cache(
        request_factory(call_required=False), adapter, ValidatedJsonCache(tmp_path)
    )
    assert adapter.call_count == 0
    assert result.source == "not_required"
    assert result.extraction is None


def test_invalid_live_response_is_not_cached(tmp_path: Path) -> None:
    adapter = FakeExtractor({"submission_id": "wrong"})
    result = extract_with_cache(
        request_factory(), adapter, ValidatedJsonCache(tmp_path)
    )
    assert result.extraction is None
    assert result.source == "unavailable"
    assert list(tmp_path.rglob("*.json")) == []


def test_structured_document_conflict_cannot_be_f5_evidence() -> None:
    extraction = extraction_factory(field="payment_date", after="2026-10-01")
    structured = snapshot_factory()
    result = validate_document_extraction(extraction, request_factory(), structured)
    assert "STRUCTURED_DOCUMENT_CONFLICT" in {item.value for item in result.warning_codes}
    assert result.usable_changes is False
    assert result.conflicts


def test_offline_never_calls_adapter_and_valid_cache_is_used(tmp_path: Path) -> None:
    first = FakeExtractor(extraction_factory())
    cache = ValidatedJsonCache(tmp_path)
    assert extract_with_cache(request_factory(), first, cache).source == "live"
    offline = FakeExtractor(RuntimeError("adapter must not run"))
    result = extract_with_cache(
        request_factory(mode=AiMode.OFFLINE), offline, cache
    )
    assert offline.call_count == 0
    assert result.source == "cache"


def test_invalid_field_or_missing_source_fails_open(tmp_path: Path) -> None:
    bad = DocumentExtraction(
        submission_id="20260710000002",
        changed_fields=[
            DocumentChangedField(
                field="not.a.canonical.path", before="a", after="b", source_page=1
            )
        ],
    )
    result = extract_with_cache(request_factory(), FakeExtractor(bad), ValidatedJsonCache(tmp_path))
    assert result.source == "unavailable"
    assert result.usable_changes is False
