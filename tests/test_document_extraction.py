from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import os
import subprocess
import sys

import pytest
from jsonschema import ValidationError as JsonSchemaValidationError
from jsonschema import validate as validate_json_schema
from pydantic import ValidationError

from signaldart.ai_cache import ValidatedJsonCache
from signaldart.document_ai import (
    UpstageDocumentExtractor,
    extract_with_cache,
    parse_upstage_document_response,
    validate_document_extraction,
)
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
    network_capable = False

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
                source_section=None,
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
                field="not.a.canonical.path", before="a", after="b", source_page=1,
                source_section=None,
            )
        ],
    )
    result = extract_with_cache(request_factory(), FakeExtractor(bad), ValidatedJsonCache(tmp_path))
    assert result.source == "unavailable"
    assert result.usable_changes is False


class NetworkSpyExtractor:
    adapter_version = "network-spy-v1"
    network_capable = True

    def __init__(self) -> None:
        self.call_count = 0

    def extract(self, request: DocumentExtractionRequest) -> object:
        self.call_count += 1
        return extraction_factory()


def test_fake_mode_rejects_network_capable_or_unknown_adapter_without_call(
    tmp_path: Path,
) -> None:
    network = NetworkSpyExtractor()
    result = extract_with_cache(request_factory(), network, ValidatedJsonCache(tmp_path))
    assert network.call_count == 0
    assert result.source == "unavailable"

    class UnknownAdapter:
        adapter_version = "unknown-v1"

        def extract(self, request: DocumentExtractionRequest) -> object:
            raise AssertionError("unknown adapter must not run in fake mode")

    assert extract_with_cache(
        request_factory(), UnknownAdapter(), ValidatedJsonCache(tmp_path)
    ).source == "unavailable"


def test_changed_field_pydantic_and_json_schema_locator_contract_agree() -> None:
    schema = json.loads(
        (Path(__file__).parents[1] / "assets/document-extract-schema.json").read_text(
            encoding="utf-8"
        )
    )
    valid = extraction_factory().model_dump(mode="json")
    validate_json_schema(valid, schema)

    for mutation in ("missing_before", "no_locator", "blank_section"):
        payload = extraction_factory().model_dump(mode="json")
        changed = payload["changed_fields"][0]
        if mutation == "missing_before":
            del changed["before"]
        elif mutation == "no_locator":
            changed["source_page"] = None
            changed["source_section"] = None
        else:
            changed["source_page"] = None
            changed["source_section"] = "   "
        with pytest.raises(JsonSchemaValidationError):
            validate_json_schema(payload, schema)
        with pytest.raises(ValidationError):
            DocumentExtraction.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize("blank_field", ["", "   ", "\t\r\n"])
def test_changed_field_pydantic_and_json_schema_reject_blank_field(
    blank_field: str,
) -> None:
    schema = json.loads(
        (Path(__file__).parents[1] / "assets/document-extract-schema.json").read_text(
            encoding="utf-8"
        )
    )
    payload = extraction_factory().model_dump(mode="json")
    payload["changed_fields"][0]["field"] = blank_field

    with pytest.raises(JsonSchemaValidationError):
        validate_json_schema(payload, schema)
    with pytest.raises(ValidationError):
        DocumentExtraction.model_validate_json(json.dumps(payload))


def test_default_pytest_deselects_integration_and_explicit_marker_opts_in() -> None:
    environment = os.environ.copy()
    repository_root = Path(__file__).parents[1]
    integration_test = (
        repository_root / "tests/integration/test_upstage_document_ai.py"
    )
    # Even a credential-looking environment must be harmless during this
    # collect-only contract check.
    environment.update(
        {
            "UPSTAGE_DOCUMENT_AI_URL": "https://must-not-run.invalid",
            "UPSTAGE_API_KEY": "must-not-run",
            "UPSTAGE_DOCUMENT_PATH": str(integration_test),
            "UPSTAGE_DOCUMENT_SUBMISSION_ID": "20260710000002",
        }
    )

    default = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "--collect-only", str(integration_test)],
        cwd=repository_root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert default.returncode == 5
    assert "deselected" in default.stdout

    explicit = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--collect-only",
            "-m",
            "integration",
            str(integration_test),
        ],
        cwd=repository_root,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert explicit.returncode == 0, explicit.stdout + explicit.stderr
    assert "test_real_document_ai_response_validates_canonical_extraction" in explicit.stdout


def test_same_bytes_other_submission_is_live_but_not_claimed_cached(
    tmp_path: Path,
) -> None:
    cache = ValidatedJsonCache(tmp_path)
    request_a = request_factory()
    result_a = extract_with_cache(request_a, FakeExtractor(extraction_factory()), cache)
    assert result_a.source == "live"

    request_b = request_a.model_copy(update={"submission_id": "20260710000003"})
    extraction_b = extraction_factory().model_copy(update={"submission_id": request_b.submission_id})
    result_b = extract_with_cache(request_b, FakeExtractor(extraction_b), cache)
    assert result_b.source == "live"
    assert result_b.usable_changes is True
    assert "AI_CACHE_INVALID" in {warning.value for warning in result_b.warning_codes}

    offline_b = request_b.model_copy(update={"mode": AiMode.OFFLINE})
    missed = extract_with_cache(offline_b, FakeExtractor(extraction_b), cache)
    assert missed.source == "unavailable"
    assert "AI_CACHE_INVALID" in {warning.value for warning in missed.warning_codes}


def test_versioned_provider_parser_binds_submission_from_document_envelope() -> None:
    provider_payload = {
        "model": "document-parse",
        "content": {
            "markdown": """```json
{"correction_reason":"payment schedule","changed_fields":[{"field":"payment_date","before":"2026-09-01","after":"2026-10-01","evidence_text":"changed","source_page":2,"source_section":null}],"collateral_change":null,"put_option_change":null,"call_option_change":null,"extraction_confidence":"high"}
```"""
        },
    }
    parsed = parse_upstage_document_response(provider_payload, request_factory())
    assert parsed.submission_id == "20260710000002"
    assert parsed.changed_fields[0].field == "payment_date"
    assert parsed.changed_fields[0].source_page == 2


def test_upstage_adapter_uses_versioned_provider_parser_and_three_attempt_cap() -> None:
    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {
                "content": {
                    "text": json.dumps(
                        {
                            "changed_fields": [
                                {
                                    "field": "payment_date",
                                    "before": "2026-09-01",
                                    "after": "2026-10-01",
                                    "evidence_text": "changed",
                                    "source_page": 1,
                                    "source_section": None,
                                }
                            ]
                        }
                    )
                }
            }

    class Session:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        def post(self, endpoint: str, **kwargs: object) -> Response:
            self.calls.append({"endpoint": endpoint, **kwargs})
            return Response()

    session = Session()
    adapter = UpstageDocumentExtractor(
        api_key="secret", session=session, max_attempts=99
    )
    parsed = adapter.extract(request_factory(mode=AiMode.PREFER_LIVE))
    assert parsed.submission_id == "20260710000002"
    assert adapter.max_attempts == 3
    assert len(session.calls) == 1
