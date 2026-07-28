from __future__ import annotations

import json
import io
from pathlib import Path
import os
import subprocess
import sys
import zipfile
from datetime import date
from decimal import Decimal

import pytest
from jsonschema import ValidationError as JsonSchemaValidationError
from jsonschema import validate as validate_json_schema
from pydantic import ValidationError

from signaldart.ai_cache import ValidatedJsonCache
from signaldart.document_ai import (
    DocumentExtractionError,
    UpstageDocumentExtractor,
    extract_with_cache,
    normalise_document_extraction,
    parse_upstage_document_response,
    validate_document_extraction,
)
from signaldart.schemas import (
    AiMode,
    ConfidenceLevel,
    DocumentChangedField,
    DocumentExtraction,
    DocumentOriginalReference,
    DocumentExtractionRequest,
    DocumentSnapshotField,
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


def _document_zip(submission_id: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            f"{submission_id}.xml",
            (
                "<DOCUMENT><TABLE><TR><TD>회차</TD><TD>20</TD></TR>"
                "<TR><TD>이사회결의일</TD><TD>2026-05-26</TD></TR>"
                "</TABLE></DOCUMENT>"
            ),
        )
    return buffer.getvalue()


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


def test_same_bytes_other_submission_preserves_invalid_cache_without_overwrite(
    tmp_path: Path,
) -> None:
    cache = ValidatedJsonCache(tmp_path)
    request_a = request_factory()
    result_a = extract_with_cache(request_a, FakeExtractor(extraction_factory()), cache)
    assert result_a.source == "live"

    request_b = request_a.model_copy(update={"submission_id": "20260710000003"})
    extraction_b = extraction_factory().model_copy(update={"submission_id": request_b.submission_id})
    adapter_b = FakeExtractor(extraction_b)
    result_b = extract_with_cache(request_b, adapter_b, cache)
    assert result_b.source == "unavailable"
    assert result_b.usable_changes is False
    assert adapter_b.call_count == 0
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


def test_v2_parser_extracts_snapshot_fields_and_original_reference() -> None:
    payload = {
        "content": {
            "markdown": """
| 항목 | 값 | 근거 | 섹션 |
| --- | --- | --- | --- |
| 회차 | 20 | 회차 20 | 사채 발행결정 본문 |
| 이사회결의일 | 2026-05-26 | 이사회결의일 2026-05-26 | 사채 발행결정 본문 |
| 납입일 | 2026-06-04 | 납입일 2026-06-04 | 사채 발행결정 본문 |
| 최초제출일 | 2026-05-26 | 최초제출일 2026-05-26 | 정정신고 2번 |
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        ("bond_round", "20"),
        ("board_decision_date", date(2026, 5, 26)),
        ("payment_date", date(2026, 6, 4)),
    ]
    assert parsed.original_reference is not None
    assert parsed.original_reference.first_submission_date == date(2026, 5, 26)
    assert all(item.source_section for item in parsed.snapshot_fields)


def test_v2_parser_accepts_realistic_html_snapshot_table() -> None:
    payload = {
        "content": {
            "html": """
<table><tr><th>항목</th><th>값</th><th>근거</th><th>섹션</th></tr>
<tr><td>회차</td><td>20</td><td>회차 20</td><td>사채 발행결정 본문</td></tr>
<tr><td>납입일</td><td>2026-06-04</td><td>납입일 2026-06-04</td><td>본문</td></tr>
</table>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [item.field for item in parsed.snapshot_fields] == [
        "bond_round",
        "payment_date",
    ]


def test_v2_parser_accepts_split_paragraph_labels_and_korean_dates() -> None:
    payload = {
        "api": "2.0",
        "content": {
            "html": """
<p>전환사채권 발행결정</p>
<p>I 회차</p>
<p>20</p>
<p>- - - source window - - -</p>
<p>| 5. 사채만기일</p>
<p>2029년 06월 04일</p>
<p>| 12. 납입일</p>
<p>2026년 06월 04일</p>
<p>| 17. 이사회결의일(결정일)<br>2026년 05월 26일</p>
<p>| 2. 정정대상 공시서류의 최초제출일 :</p>
<p>2026년 05월 26일</p>
"""
        },
        "elements": [],
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        ("bond_round", "20"),
        ("maturity_date", date(2029, 6, 4)),
        ("payment_date", date(2026, 6, 4)),
        ("board_decision_date", date(2026, 5, 26)),
    ]
    assert parsed.original_reference is not None
    assert parsed.original_reference.first_submission_date == date(2026, 5, 26)


def test_v2_parser_extracts_extended_f5_snapshot_fields() -> None:
    payload = {
        "content": {
            "html": """
<p>| 2. 사채의 권면(전자등록)총액 (원) | 7,600,000,000</p>
<p>| 시설자금 (원) | 8,000,000,000</p>
<p>| 운영자금 (원) | -</p>
<p>| 9- 1. 옵션에 관한 사항 |
[조기상환(Put Option)] 2024년 08월 09일부터 행사</p>
<p>| 16. 담보제공에 관한 사항 |
미래에셋증권 계좌 예금담보 25억원</p>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        ("amount_krw", Decimal("7600000000")),
        ("use_of_proceeds.facility_krw", Decimal("8000000000")),
        ("use_of_proceeds.operating_krw", Decimal("0")),
        (
            "put_option",
            "[조기상환(Put Option)] 2024년 08월 09일부터 행사",
        ),
        (
            "collateral.exists",
            True,
        ),
        (
            "collateral.collateral_type",
            "미래에셋증권 계좌 예금담보 25억원",
        ),
    ]


def test_v2_parser_extracts_counterparty_entity_and_metadata_from_vertical_table(
) -> None:
    payload = {
        "content": {
            "html": """
<p>【사채발행 대상 법인 또는 단체가 권리 행사로 주주가 되는 경우】</p>
<p>(1) 법인 또는 단체에 관한 기본정보</p>
<p>명 칭</p><p>출자자수(명)</p>
<p>대표이사(대표조합원)</p><p>업무집행자(업무집행조합원)</p>
<p>최대주주(최대출자자)</p>
<p>성명</p><p>지분(%)</p><p>성명</p><p>지분(%)</p>
<p>성명</p><p>지분(%)</p>
<p>SignalDART source excerpt | 20260710000002</p>
<p>캔디엑스홀딩스 유한회사</p><p>1</p>
<p>유기홍</p><p>-</p><p>-</p><p>-</p>
<footer>조은희<br>100</footer><footer>page 2</footer>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    values = {
        item.field: item.value
        for item in parsed.snapshot_fields
    }
    assert values["counterparty_entity"] == "캔디엑스홀딩스 유한회사"
    assert values["counterparty_metadata"] == {
        "representative_name": "유기홍",
        "max_shareholder_name": "조은희",
        "max_shareholder_stake_pct": "100",
    }


def test_v2_parser_prefers_detailed_collateral_terms_over_reference_text(
) -> None:
    payload = {
        "content": {
            "html": """
<p>| 16. 담보제공에 관한 사항 | 하기 담보제공에 관한 사항 참조</p>
<p>상기 16. 담보제공에 관한 사항
“발행회사”가 부담하는 일체의 채무를 담보하기 위하여<br>
미래에셋증권 계좌에 예금담보 60억원을 예금담보한다.</p>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        ("collateral.exists", True),
        (
            "collateral.collateral_type",
            "“발행회사”가 부담하는 일체의 채무를 담보하기 위하여 "
            "미래에셋증권 계좌에 예금담보 60억원을 예금담보한다.",
        )
    ]


def test_v2_parser_stops_long_text_at_following_table_headings() -> None:
    payload = {
        "content": {
            "html": """
<p>| 상환방법 | 만기일에 원금을 일시 상환한다.</p>
<p>전환에 따라 발행할 주식</p>
<p>| 16. 담보제공에 관한 사항 | 하기 담보제공에 관한 사항 참조</p>
<p>상기 16. 담보제공에 관한 사항<br>
미래에셋증권 계좌에 예금담보 60억원을 예금담보한다. |
【 특 정인에 대한 대상자별 사채발행내역】</p>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        ("repayment_method", "만기일에 원금을 일시 상환한다."),
        ("collateral.exists", True),
        (
            "collateral.collateral_type",
            "미래에셋증권 계좌에 예금담보 60억원을 예금담보한다.",
        ),
    ]


def test_v2_parser_trims_following_heading_from_direct_snapshot_value() -> None:
    parsed = parse_upstage_document_response(
        {
            "submission_id": "20260710000002",
            "snapshot_fields": [
                {
                    "field": "collateral.collateral_type",
                    "value": (
                        "미래에셋증권 계좌에 예금담보 60억원을 예금담보한다. | "
                        "【 특 정인에 대한 대상자별 사채발행내역】"
                    ),
                    "evidence_text": "담보 상세",
                }
            ],
        },
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        (
            "collateral.collateral_type",
            "미래에셋증권 계좌에 예금담보 60억원을 예금담보한다.",
        )
    ]


def test_v2_parser_treats_index_paragraph_breaks_as_logical_rows() -> None:
    payload = {
        "content": {
            "html": """
<p data-category="index">
정정대상 공시서류의 최초제출일<br>
2026년 05월 26일<br>
전환사채권 발행결정<br>
회차<br>
20<br>
사채만기일<br>
2029년 06월 23일<br>
납입일<br>
2026년 06월 23일<br>
이사회결의일(결정일)<br>
2026년 05월 26일
</p>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        ("bond_round", "20"),
        ("maturity_date", date(2029, 6, 23)),
        ("payment_date", date(2026, 6, 23)),
        ("board_decision_date", date(2026, 5, 26)),
    ]
    assert parsed.original_reference is not None
    assert parsed.original_reference.first_submission_date == date(2026, 5, 26)


def test_v2_parser_reads_original_reference_from_heading_rows() -> None:
    payload = {
        "content": {
            "html": """
<h1>
주요사항보고서(전환사채권발행결정)<br>
정정대상 공시서류의 최초제출일<br>
2026년 05월 26일
</h1>
<p>회차<br>20<br>이사회결의일(결정일)<br>2026년 05월 26일</p>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert parsed.original_reference is not None
    assert parsed.original_reference.first_submission_date == date(2026, 5, 26)
    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        ("bond_round", "20"),
        ("board_decision_date", date(2026, 5, 26)),
    ]


def test_v2_parser_normalizes_legacy_dotted_snapshot_date() -> None:
    payload = {
        "content": {
            "html": """
<p>회차<br>29<br>이사회결의일(결정일)<br>2021.04.14</p>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        ("bond_round", "29"),
        ("board_decision_date", date(2021, 4, 14)),
    ]


def test_v2_parser_normalizes_spaced_dotted_original_reference() -> None:
    payload = {
        "content": {
            "html": """
<p>정정대상 공시서류의 최초제출일 : 2022. 10. 06</p>
<p>회차<br>25<br>이사회결의일(결정일)<br>2022.10.06</p>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert parsed.original_reference is not None
    assert parsed.original_reference.first_submission_date == date(
        2022,
        10,
        6,
    )


def test_v2_parser_reads_label_and_value_from_vertical_table_cells() -> None:
    payload = {
        "content": {
            "html": """
<table>
  <tr><td>|</td><td>1.</td><td>사채의 종류</td></tr>
  <tr><td>|</td><td>회차</td></tr>
  <tr><td>20</td><td></td></tr>
</table>
<p>이사회결의일(결정일)<br>2026년 05월 26일</p>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        ("bond_round", "20"),
        ("board_decision_date", date(2026, 5, 26)),
    ]


def test_v2_parser_preserves_explicit_zero_allocation_provenance() -> None:
    payload = {
        "content": {
            "html": """
<table><tr><td>
전환사채권 발행결정 | 1. 사채의 종류 | 회차 | 29
- - - source window - - -
무기명식 이권부 무보증 사모전환사채 |
2. 사채의 권면(전자등록)총액 (원) | 5,000,000,000
- - - source window - - - |
시설자금 (원) | - | 운영자금 (원) | 5,000,000,000 |
5. 사채만기일 | 2024.05.14 - - - source window - - -
</td></tr></table>
<p>| 15. 이사회결의일(결정일) | 2021.04.14</p>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    fields = {
        item.field: item
        for item in parsed.snapshot_fields
    }
    assert fields["bond_round"].value == "29"
    assert fields["amount_krw"].value == Decimal("5000000000")
    facility = fields["use_of_proceeds.facility_krw"]
    assert facility.value == Decimal("0")
    assert "시설자금 (원) | -" in facility.evidence_text
    assert fields["use_of_proceeds.operating_krw"].value == Decimal(
        "5000000000"
    )
    assert fields["maturity_date"].value == date(2024, 5, 14)
    assert fields["board_decision_date"].value == date(2021, 4, 14)


def test_v2_parser_merges_changed_table_with_paragraph_snapshot() -> None:
    payload = {
        "content": {
            "html": """
<table>
  <tr><th>항목</th><th>변경전</th><th>변경후</th></tr>
  <tr><td>납입일</td><td>2026-06-23</td><td>2026-07-01</td></tr>
</table>
<p>회차<br>20<br>이사회결의일(결정일)<br>2026년 05월 26일</p>
<h1>정정대상 공시서류의 최초제출일<br>2026년 05월 26일</h1>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.before, item.after) for item in parsed.changed_fields] == [
        ("payment_date", date(2026, 6, 23), date(2026, 7, 1))
    ]
    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        ("bond_round", "20"),
        ("board_decision_date", date(2026, 5, 26)),
    ]
    assert parsed.original_reference is not None
    assert parsed.original_reference.first_submission_date == date(2026, 5, 26)
    assert all(
        item.source_section == "content.html"
        for item in (*parsed.changed_fields, *parsed.snapshot_fields)
    )
    assert parsed.original_reference.source_section == "content.html"


@pytest.mark.parametrize(
    ("before_header", "after_header"),
    [
        ("정정 전", "정정 후"),
        ("변경 전", "변경 후"),
        ("정정 I 전", "정정 I 후"),
    ],
)
def test_v2_parser_normalizes_spaced_change_headers(
    before_header: str,
    after_header: str,
) -> None:
    payload = {
        "content": {
            "html": f"""
<table>
  <tr><th>항목</th><th>{before_header}</th><th>{after_header}</th></tr>
  <tr><td>납입일</td><td>2026-06-23</td><td>2026-07-01</td></tr>
</table>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.before, item.after) for item in parsed.changed_fields] == [
        ("payment_date", date(2026, 6, 23), date(2026, 7, 1))
    ]
    assert parsed.snapshot_fields == ()


def test_v2_parser_rejects_incomplete_change_table_instead_of_snapshot_fallback() -> None:
    payload = {
        "content": {
            "html": """
<table>
  <tr><th>항목</th><th>정정 전</th></tr>
  <tr><td>납입일</td><td>2026-06-23</td></tr>
</table>
"""
        }
    }

    with pytest.raises(DocumentExtractionError, match="change table"):
        parse_upstage_document_response(
            payload,
            request_factory(),
            parser_version="upstage-document-parse-v2",
        )


def test_v2_parser_rejects_conflicting_split_snapshot_values() -> None:
    payload = {
        "content": {"html": "<h1>회차<br>20</h1>"},
        "elements": [{"html": "<table><tr><td>회차</td><td>21</td></tr></table>"}],
    }

    with pytest.raises(DocumentExtractionError, match="conflicting"):
        parse_upstage_document_response(
            payload,
            request_factory(),
            parser_version="upstage-document-parse-v2",
        )


def test_v2_parser_accepts_heading_only_snapshot_rows() -> None:
    parsed = parse_upstage_document_response(
        {
            "content": {
                "html": (
                    "<h1>회차 | 20</h1>"
                    "<p>| 17. 이사회결의일(결정일) "
                    "I 2026년 05월 26일</p>"
                )
            }
        },
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        ("bond_round", "20"),
        ("board_decision_date", date(2026, 5, 26)),
    ]
    assert parsed.snapshot_fields[0].source_section == "content.html"


def test_v2_parser_does_not_bind_narrative_field_mentions() -> None:
    payload = {
        "content": {
            "html": """
<p>납입일은 추후 변경될 수 있습니다.</p>
<p>2026년 07월 01일</p>
<p>회차</p>
<p>20</p>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        ("bond_round", "20")
    ]


def test_v2_parser_keeps_multiple_html_tables_independent() -> None:
    payload = {
        "content": {
            "html": """
<table>
  <tr><th>항목</th><th>변경전</th><th>변경후</th></tr>
  <tr><td>납입일</td><td>2026-06-23</td><td>2026-07-01</td></tr>
</table>
<table>
  <tr><th>항목</th><th>값</th></tr>
  <tr><td>회차</td><td>20</td></tr>
  <tr><td>이사회결의일(결정일)</td><td>2026년 05월 26일</td></tr>
</table>
"""
        }
    }

    parsed = parse_upstage_document_response(
        payload,
        request_factory(),
        parser_version="upstage-document-parse-v2",
    )

    assert [(item.field, item.after) for item in parsed.changed_fields] == [
        ("payment_date", date(2026, 7, 1))
    ]
    assert [(item.field, item.value) for item in parsed.snapshot_fields] == [
        ("bond_round", "20"),
        ("board_decision_date", date(2026, 5, 26)),
    ]


def test_v2_parser_rejects_malformed_candidate_beside_valid_paragraph() -> None:
    payload = {
        "content": {
            "text": (
                '{"changed_fields":[{"field":"payment_date"}]}'
            ),
            "html": "<p>회차 | 20</p>",
        }
    }

    with pytest.raises(DocumentExtractionError):
        parse_upstage_document_response(
            payload,
            request_factory(),
            parser_version="upstage-document-parse-v2",
        )


def test_v2_parser_rejects_changed_after_snapshot_conflict() -> None:
    payload = {
        "content": {
            "html": """
<table>
  <tr><th>항목</th><th>변경전</th><th>변경후</th></tr>
  <tr><td>납입일</td><td>2026-06-23</td><td>2026-07-01</td></tr>
</table>
<p>납입일 | 2026년 07월 02일</p>
"""
        }
    }

    with pytest.raises(DocumentExtractionError, match="conflicting"):
        parse_upstage_document_response(
            payload,
            request_factory(),
            parser_version="upstage-document-parse-v2",
        )


def test_snapshot_normalisation_rejects_invalid_field_instead_of_dropping() -> None:
    valid = DocumentExtraction(
        submission_id="20260710000002",
        snapshot_fields=(
            DocumentSnapshotField(
                field="amount_krw",
                value="1200000000",
                evidence_text="사채의 권면총액 1,200,000,000",
                source_page=None,
                source_section="사채 발행결정 본문",
            ),
        ),
        original_reference=DocumentOriginalReference(
            first_submission_date=date(2026, 5, 26),
            evidence_text="최초제출일 2026-05-26",
            source_page=None,
            source_section="정정신고 2번",
        ),
    )
    normalized = normalise_document_extraction(valid)
    assert normalized.snapshot_fields[0].value == Decimal("1200000000")

    payload = valid.model_dump(mode="json")
    payload["snapshot_fields"][0]["field"] = "unsupported"
    with pytest.raises(Exception, match="contract|canonical|invalid"):
        normalise_document_extraction(payload)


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


def test_v2_upstage_adapter_uploads_derived_pdf_for_opendart_zip() -> None:
    class Response:
        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {
                "content": {
                    "markdown": (
                        "| 항목 | 값 | 근거 | 섹션 |\n"
                        "| --- | --- | --- | --- |\n"
                        "| 회차 | 20 | 회차 20 | 사채 발행결정 본문 |"
                    )
                }
            }

    class Session:
        def __init__(self) -> None:
            self.calls: list[dict[str, object]] = []

        def post(self, endpoint: str, **kwargs: object) -> Response:
            self.calls.append({"endpoint": endpoint, **kwargs})
            return Response()

    submission_id = "20260710000002"
    raw_archive = _document_zip(submission_id)
    session = Session()
    adapter = UpstageDocumentExtractor(
        api_key="secret",
        session=session,
    )
    request = request_factory(
        mode=AiMode.PREFER_LIVE,
        document_bytes=raw_archive,
    )

    extraction = adapter.extract(request)

    assert extraction.snapshot_fields[0].field == "bond_round"
    uploaded = session.calls[0]["files"]["document"]
    assert uploaded[0] == f"{submission_id}.pdf"
    assert uploaded[1].startswith(b"%PDF")
    assert uploaded[2] == "application/pdf"
    assert raw_archive not in uploaded[1]


def test_prefer_live_valid_cache_hit_makes_zero_adapter_calls(
    tmp_path: Path,
) -> None:
    request = request_factory(mode=AiMode.PREFER_LIVE)
    cache = ValidatedJsonCache(tmp_path)
    first = FakeExtractor(extraction_factory())
    assert extract_with_cache(request, first, cache).source == "live"

    second = FakeExtractor(RuntimeError("cache hit must skip adapter"))
    result = extract_with_cache(request, second, cache)

    assert result.source == "cache"
    assert second.call_count == 0
