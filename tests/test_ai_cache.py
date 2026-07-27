from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from signaldart.ai_cache import ValidatedJsonCache
from signaldart.document_ai import document_cache_key
from signaldart.schemas import ConfidenceLevel, DocumentExtraction


def test_document_cache_key_changes_with_bytes_schema_or_adapter() -> None:
    base = document_cache_key(b"doc", "1.0", "adapter-1")
    assert base != document_cache_key(b"doc2", "1.0", "adapter-1")
    assert base != document_cache_key(b"doc", "2.0", "adapter-1")
    assert base != document_cache_key(b"doc", "1.0", "adapter-2")


def test_cache_round_trip_revalidates_metadata_and_payload(tmp_path: Path) -> None:
    cache = ValidatedJsonCache(tmp_path)
    payload = DocumentExtraction(
        submission_id="20260710000002", extraction_confidence=ConfidenceLevel.HIGH
    )
    assert cache.write(
        case_id="case-a",
        namespace="document_ai",
        cache_key="a" * 64,
        schema_version="1.0",
        adapter_version="adapter-1",
        payload=payload,
    )
    found = cache.read(
        case_id="case-a",
        namespace="document_ai",
        cache_key="a" * 64,
        schema_version="1.0",
        adapter_version="adapter-1",
        model_type=DocumentExtraction,
        expected_submission_id="20260710000002",
    )
    assert found.payload == payload
    assert found.warning_codes == ()
    path = tmp_path / "replay/cases/case-a/ai_cache/document_ai" / ("a" * 64 + ".json")
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert datetime.fromisoformat(raw["validated_at"]).tzinfo is not None


def test_corrupt_or_wrong_submission_cache_is_miss_not_overwritten(tmp_path: Path) -> None:
    cache = ValidatedJsonCache(tmp_path)
    key = "b" * 64
    payload = DocumentExtraction(submission_id="20260710000001")
    assert cache.write("case-a", "document_ai", key, "1.0", "adapter-1", payload)
    missed = cache.read(
        "case-a", "document_ai", key, "1.0", "adapter-1", DocumentExtraction,
        expected_submission_id="20260710000002",
    )
    assert missed.payload is None
    assert {warning.value for warning in missed.warning_codes} == {"AI_CACHE_INVALID"}
    path = tmp_path / "replay/cases/case-a/ai_cache/document_ai" / f"{key}.json"
    original = path.read_text(encoding="utf-8")
    path.write_text("{not-json", encoding="utf-8")
    invalid = cache.read("case-a", "document_ai", key, "1.0", "adapter-1", DocumentExtraction)
    assert invalid.payload is None
    assert invalid.warning_codes
    assert path.read_text(encoding="utf-8") != original
    assert not cache.write("case-a", "document_ai", key, "1.0", "adapter-1", payload)
    assert path.read_text(encoding="utf-8") == "{not-json"
