from __future__ import annotations

import csv
import json
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from signaldart.dart_client import RawApiResponse, RawBinaryResponse
from signaldart.handoff_adapter import load_handoff_bundle
from signaldart.handoff_exporter import (
    HandoffExportError,
    HandoffExporter,
)


def _raw_json(
    endpoint: str,
    payload: dict[str, object],
    *,
    content: bytes | None = None,
) -> RawApiResponse:
    rows = payload.get("list")
    submission_ids = tuple(
        str(row["rcept_no"])
        for row in rows
        if isinstance(row, dict) and row.get("rcept_no")
    ) if isinstance(rows, list) else ()
    return RawApiResponse(
        endpoint=endpoint,
        request_params={"corp_code": "00101044"},
        content=content or json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        payload=payload,
        submission_ids=submission_ids,
    )


class FakeHandoffClient:
    def __init__(
        self,
        *,
        pages: tuple[RawApiResponse, ...],
        cb: RawApiResponse,
        financials: dict[str, RawApiResponse] | None = None,
        documents: dict[str, RawBinaryResponse | None] | None = None,
    ) -> None:
        self.pages = pages
        self.cb = cb
        self.financials = financials or {}
        self.documents = documents or {}
        self.calls: list[tuple[str, ...]] = []

    def fetch_disclosure_pages(
        self, corp_code: str, start: date, end: date
    ) -> tuple[RawApiResponse, ...]:
        self.calls.append(
            ("disclosures", corp_code, start.isoformat(), end.isoformat())
        )
        return self.pages

    def fetch_cb_response(
        self, corp_code: str, start: date, end: date
    ) -> RawApiResponse:
        self.calls.append(("cb", corp_code, start.isoformat(), end.isoformat()))
        return self.cb

    def fetch_financial_response(
        self,
        corp_code: str,
        business_year: int,
        report_code: str,
        fs_div: str,
    ) -> RawApiResponse:
        self.calls.append(
            (
                "financial",
                corp_code,
                str(business_year),
                report_code,
                fs_div,
            )
        )
        return self.financials[fs_div]

    def fetch_document(self, submission_id: str) -> RawBinaryResponse | None:
        self.calls.append(("document", submission_id))
        return self.documents[submission_id]


def _exporter(client: FakeHandoffClient, *, secret: str = "secret") -> HandoffExporter:
    return HandoffExporter(
        client,
        forbidden_secret=secret,
        clock=lambda: datetime(2026, 7, 28, 9, 35, 16, tzinfo=UTC),
        bundle_id_factory=lambda: "team-source",
    )


def _disclosure_page(rows: list[dict[str, object]]) -> RawApiResponse:
    return _raw_json(
        "https://opendart.fss.or.kr/api/list.json",
        {"status": "000", "total_page": "1", "list": rows},
        content=(
            json.dumps(
                {"status": "000", "total_page": "1", "list": rows},
                ensure_ascii=False,
                separators=(",", ":"),
            )
            + "\n"
        ).encode("utf-8"),
    )


def _financial(status: str) -> RawApiResponse:
    return _raw_json(
        "https://opendart.fss.or.kr/api/fnlttSinglAcntAll.json",
        {"status": status, "list": []},
    )


def _document(submission_id: str, content: bytes = b"PK exact") -> RawBinaryResponse:
    return RawBinaryResponse(
        endpoint="https://opendart.fss.or.kr/api/document.xml",
        request_params={"rcept_no": submission_id},
        content=content,
        submission_ids=(submission_id,),
    )


def test_export_control_company_preserves_no_data_and_builds_valid_bundle(
    tmp_path: Path,
) -> None:
    page = _raw_json(
        "https://opendart.fss.or.kr/api/list.json",
        {"status": "013", "message": "none"},
        content=b'{"status":"013","message":"none"}',
    )
    cb = _raw_json(
        "https://opendart.fss.or.kr/api/cvbdIsDecsn.json",
        {"status": "013", "message": "none"},
        content=b'{"status":"013","message":"none"}',
    )
    client = FakeHandoffClient(pages=(page,), cb=cb)

    result = _exporter(client).export(
        [("00126380", "삼성전자")],
        date(2020, 1, 1),
        date(2026, 7, 28),
        tmp_path,
    )

    loaded = load_handoff_bundle(result.bundle_root)
    assert loaded.manifest.bundle_id == "team-source"
    assert {item.spec.role for item in loaded.files} == {
        "disclosure_page",
        "cb_response",
    }
    assert result.zip_path.is_file()
    with result.collection_summary_path.open(encoding="utf-8") as stream:
        assert list(csv.DictReader(stream)) == []


def test_export_uses_newest_periodic_report_and_preserves_cfs_fallback(
    tmp_path: Path,
) -> None:
    cb_id = "20260526000523"
    rows = [
        {
            "corp_code": "00101044",
            "rcept_no": "20250318001001",
            "rcept_dt": "20250318",
            "report_nm": "사업보고서 (2024.12)",
        },
        {
            "corp_code": "00101044",
            "rcept_no": "20260515001002",
            "rcept_dt": "20260515",
            "report_nm": "분기보고서 (2026.03)",
        },
        {
            "corp_code": "00101044",
            "rcept_no": cb_id,
            "rcept_dt": "20260526",
            "report_nm": "주요사항보고서(전환사채권발행결정)",
        },
        {
            "corp_code": "00101044",
            "rcept_no": "20260814001003",
            "rcept_dt": "20260814",
            "report_nm": "반기보고서 (2026.06)",
        },
    ]
    page = _disclosure_page(rows)
    cb = _raw_json(
        "https://opendart.fss.or.kr/api/cvbdIsDecsn.json",
        {"status": "000", "list": [rows[2]]},
    )
    client = FakeHandoffClient(
        pages=(page,),
        cb=cb,
        financials={"CFS": _financial("013"), "OFS": _financial("000")},
        documents={cb_id: _document(cb_id)},
    )

    result = _exporter(client).export(
        [("00101044", "에이프로젠바이오로직스")],
        date(2020, 1, 1),
        date(2026, 7, 28),
        tmp_path,
    )

    loaded = load_handoff_bundle(result.bundle_root)
    financials = [
        item.spec for item in loaded.files if item.spec.role == "financial_rows"
    ]
    assert [(item.business_year, item.report_code, item.fs_div) for item in financials] == [
        (2026, "11013", "CFS"),
        (2026, "11013", "OFS"),
    ]
    assert [
        call for call in client.calls if call[0] == "financial"
    ] == [
        ("financial", "00101044", "2026", "11013", "CFS"),
        ("financial", "00101044", "2026", "11013", "OFS"),
    ]
    assert (
        result.bundle_root / "documents" / f"{cb_id}.zip"
    ).read_bytes() == b"PK exact"

    with result.collection_summary_path.open(encoding="utf-8") as stream:
        summary = list(csv.DictReader(stream))
    assert summary[0]["financial_cfs_status"] == "013"
    assert summary[0]["financial_ofs_status"] == "000"
    assert summary[0]["document_zip_present"] == "True"


def test_document_014_and_missing_structured_row_are_recorded(
    tmp_path: Path,
) -> None:
    cb_id = "20260526000523"
    page = _disclosure_page(
        [
            {
                "corp_code": "00101044",
                "rcept_no": cb_id,
                "rcept_dt": "20260526",
                "report_nm": "주요사항보고서(전환사채권발행결정)",
            }
        ]
    )
    client = FakeHandoffClient(
        pages=(page,),
        cb=_raw_json(
            "https://opendart.fss.or.kr/api/cvbdIsDecsn.json",
            {"status": "013", "message": "none"},
        ),
        documents={cb_id: None},
    )

    result = _exporter(client).export(
        [("00101044", "에이프로젠바이오로직스")],
        date(2020, 1, 1),
        date(2026, 7, 28),
        tmp_path,
    )

    with result.collection_summary_path.open(encoding="utf-8") as stream:
        row = list(csv.DictReader(stream))[0]
    assert row["cb_response_row_present"] == "False"
    assert row["document_zip_present"] == "False"
    assert row["document_status_014"] == "True"
    assert "NO_FINANCIAL_CANDIDATE" in row["warnings"]


def test_export_rejects_bad_dates_secret_leak_and_existing_bundle(
    tmp_path: Path,
) -> None:
    empty = _raw_json(
        "https://opendart.fss.or.kr/api/list.json",
        {"status": "013", "message": "none"},
    )
    client = FakeHandoffClient(pages=(empty,), cb=empty)
    exporter = _exporter(client)

    with pytest.raises(HandoffExportError, match="start"):
        exporter.export(
            [("00126380", "삼성전자")],
            date(2026, 7, 29),
            date(2026, 7, 28),
            tmp_path,
        )

    existing = tmp_path / "handoff" / "team-source"
    existing.mkdir(parents=True)
    with pytest.raises(HandoffExportError, match="exists"):
        exporter.export(
            [("00126380", "삼성전자")],
            date(2020, 1, 1),
            date(2026, 7, 28),
            tmp_path,
        )

    leaky_client = FakeHandoffClient(
        pages=(
            _raw_json(
                "https://opendart.fss.or.kr/api/list.json",
                {"status": "013", "message": "secret"},
                content=b'{"status":"013","message":"secret"}',
            ),
        ),
        cb=empty,
    )
    with pytest.raises(HandoffExportError, match="secret"):
        _exporter(leaky_client).export(
            [("00126380", "삼성전자")],
            date(2020, 1, 1),
            date(2026, 7, 28),
            tmp_path / "leaky",
        )


def test_zip_contains_only_the_validated_bundle_tree(tmp_path: Path) -> None:
    empty = _raw_json(
        "https://opendart.fss.or.kr/api/list.json",
        {"status": "013", "message": "none"},
    )
    result = _exporter(
        FakeHandoffClient(pages=(empty,), cb=empty)
    ).export(
        [("00126380", "삼성전자")],
        date(2020, 1, 1),
        date(2026, 7, 28),
        tmp_path,
    )

    with zipfile.ZipFile(result.zip_path) as archive:
        names = archive.namelist()
    assert names
    assert all(name.startswith("team-source/") for name in names)
    assert "team-source/handoff-manifest.yaml" in names
