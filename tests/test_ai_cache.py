from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest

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


def test_cache_publish_temp_name_stays_below_windows_path_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    relative_parent = Path(
        "replay/cases/case-a/ai_cache/document_ai"
    )
    desired_parent_length = 185
    padding_length = (
        desired_parent_length
        - len(os.fspath(tmp_path))
        - len(os.fspath(relative_parent))
        - 2
    )
    if padding_length < 1:
        pytest.skip("pytest temporary root is too long for this boundary test")
    cache = ValidatedJsonCache(tmp_path / ("x" * padding_length))
    key = "e" * 64
    destination = cache.cache_path("case-a", "document_ai", key)
    assert 250 <= len(os.fspath(destination)) < 260

    real_link = os.link

    def windows_limited_link(
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        target: str | bytes | os.PathLike[str] | os.PathLike[bytes],
    ) -> None:
        if len(os.fsdecode(source)) >= 260:
            raise FileNotFoundError("simulated Windows MAX_PATH source")
        real_link(source, target)

    monkeypatch.setattr(os, "link", windows_limited_link)
    payload = DocumentExtraction(submission_id="20260710000002")

    assert cache.write(
        "case-a",
        "document_ai",
        key,
        "1.0",
        "adapter-1",
        payload,
    )
    assert destination.is_file()


def test_cache_shortens_case_segment_when_destination_reaches_max_path(
    tmp_path: Path,
) -> None:
    case_id = "pilot_amount_dual_threshold_20221206000200"
    key = "f" * 64
    legacy_relative = (
        Path("replay/cases")
        / case_id
        / "ai_cache/document_ai"
        / f"{key}.json"
    )
    desired_legacy_length = 262
    padding_length = (
        desired_legacy_length
        - len(os.fspath(tmp_path))
        - len(os.fspath(legacy_relative))
        - 2
    )
    if padding_length < 1:
        pytest.skip("pytest temporary root is too long for this boundary test")
    cache = ValidatedJsonCache(tmp_path / ("x" * padding_length))

    destination = cache.cache_path(case_id, "document_ai", key)
    payload = DocumentExtraction(submission_id="20260710000002")

    assert len(os.fspath(destination)) < 260
    assert case_id not in destination.parts
    assert cache.write(
        case_id,
        "document_ai",
        key,
        "1.0",
        "adapter-1",
        payload,
    )
    assert cache.read(
        case_id,
        "document_ai",
        key,
        "1.0",
        "adapter-1",
        DocumentExtraction,
    ).payload == payload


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


@pytest.mark.parametrize(
    ("case_id", "namespace"),
    [(".", "document_ai"), ("..", "document_ai"), ("case-a", "."), ("case-a", "..")],
)
def test_cache_rejects_traversal_segments(
    tmp_path: Path, case_id: str, namespace: str
) -> None:
    cache = ValidatedJsonCache(tmp_path)
    with pytest.raises(ValueError, match="unsafe"):
        cache.cache_path(case_id, namespace, "c" * 64)


def test_concurrent_publish_never_overwrites_same_key_with_other_submission(
    tmp_path: Path,
) -> None:
    cache = ValidatedJsonCache(tmp_path)
    key = "d" * 64
    first = DocumentExtraction(submission_id="20260710000001")
    second = DocumentExtraction(submission_id="20260710000002")

    def publish(payload: DocumentExtraction) -> bool:
        return cache.write("case-a", "document_ai", key, "1.0", "adapter-1", payload)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(publish, (first, second)))

    assert sorted(results) == [False, True]
    path = cache.cache_path("case-a", "document_ai", key)
    original_bytes = path.read_bytes()
    record = json.loads(original_bytes)
    assert record["payload"]["submission_id"] in {
        first.submission_id,
        second.submission_id,
    }
    assert path.read_bytes() == original_bytes
