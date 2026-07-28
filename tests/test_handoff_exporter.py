"""handoff_exporter.py에 대한 단위 테스트.

실제 OpenDART 서버를 호출하지 않도록 dart_client의 fetch_*_raw 함수를 monkeypatch로
대체한다 (2026-07-28 팀 합의 기준 기능 검증).
"""

import csv
import json
import zipfile
from datetime import date

import pytest
import yaml

from signaldart import dart_client, disclosure_pipeline as dp, financial_pipeline as fp, handoff_exporter as hx


@pytest.fixture(autouse=True)
def _api_key(monkeypatch):
    monkeypatch.setenv("OPENDART_API_KEY", "test-secret-key")


def _json_bytes(obj) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


# --- 날짜 검증 (2026-07-28 팀원2 요청) ---


def test_validate_date_range_converts_yyyymmdd_to_iso():
    start_iso, end_iso = hx._validate_date_range("20200101", "20260728")

    assert start_iso == "2020-01-01"
    assert end_iso == "2026-07-28"


def test_validate_date_range_rejects_nonexistent_date():
    with pytest.raises(hx.HandoffExportError):
        hx._validate_date_range("20260230", "20260728")  # 2월 30일은 존재하지 않음


def test_validate_date_range_rejects_start_after_end():
    with pytest.raises(hx.HandoffExportError):
        hx._validate_date_range("20260728", "20200101")


@pytest.mark.parametrize("bad_value", ["", " ", "2026010", "202601011", "abcdefgh"])
def test_validate_date_range_rejects_blank_or_wrong_length(bad_value):
    with pytest.raises(hx.HandoffExportError):
        hx._validate_date_range(bad_value, "20260728")


def test_export_disclosure_pages_preserves_raw_pages_without_merging(monkeypatch, tmp_path):
    page_1 = {"status": "000", "total_page": 2, "list": [{"rcept_no": "1"}, {"rcept_no": "2"}]}
    page_2 = {"status": "000", "total_page": 2, "list": [{"rcept_no": "2"}, {"rcept_no": "3"}]}
    raw_pages = [_json_bytes(page_1), _json_bytes(page_2)]

    monkeypatch.setattr(
        dart_client, "fetch_disclosure_pages_raw", lambda corp_code, s, e: raw_pages
    )

    entries, returned_pages = hx.export_disclosure_pages("00126380", "20200101", "20260728", tmp_path)

    assert returned_pages == raw_pages
    assert len(entries) == 2
    assert entries[0]["path"] == "disclosures/00126380-page-001.json"
    assert entries[1]["path"] == "disclosures/00126380-page-002.json"
    # 페이지 2에 중복된 rcept_no "2"가 그대로 남아있어야 한다 (병합/중복제거 금지)
    assert entries[1]["submission_ids"] == ["2", "3"]
    assert (tmp_path / "disclosures" / "00126380-page-001.json").read_bytes() == raw_pages[0]
    for entry, raw in zip(entries, raw_pages):
        assert entry["sha256"] == hx._sha256_hex(raw)
        assert entry["role"] == "disclosure_page"
        assert entry["endpoint"] == hx._DISCLOSURE_LIST_ENDPOINT


def test_export_cb_records_saves_raw_bytes_and_submission_ids(monkeypatch, tmp_path):
    raw = _json_bytes({"status": "000", "list": [{"rcept_no": "20220603000364"}]})
    monkeypatch.setattr(dart_client, "fetch_cb_records_raw", lambda *a: raw)

    entry = hx.export_cb_records("00469799", "20200101", "20260728", tmp_path)

    assert entry["path"] == "cb/00469799-cvbdIsDecsn.json"
    assert entry["role"] == "cb_response"
    assert entry["sha256"] == hx._sha256_hex(raw)
    assert entry["submission_ids"] == ["20220603000364"]
    assert (tmp_path / "cb" / "00469799-cvbdIsDecsn.json").read_bytes() == raw


def test_export_financials_saves_only_cfs_when_cfs_has_data(monkeypatch, tmp_path):
    candidate = fp.ReportCandidate(
        corp_code="00469799",
        financial_rcept_no="20220331003484",
        business_year="2022",
        report_code="11011",
        as_of_date=date(2022, 6, 3),
        fs_div="CFS",
    )
    monkeypatch.setattr(fp, "select_latest_financial_report", lambda *a: candidate)

    cfs_raw = _json_bytes({"status": "000", "list": [{"account_id": "ifrs-full_Assets"}]})
    calls = []

    def fake_financials_raw(corp_code, business_year, report_code, fs_div):
        calls.append(fs_div)
        return cfs_raw

    monkeypatch.setattr(dart_client, "fetch_financials_raw", fake_financials_raw)

    entries, statuses = hx.export_financials_for_disclosure(
        "00469799", date(2022, 6, 3), tmp_path
    )

    assert calls == ["CFS"]
    assert statuses == {"CFS": "000"}
    assert len(entries) == 1
    entry = entries[0]
    assert entry["path"] == "financials/20220331003484-CFS.json"
    assert entry["financial_submission_id"] == "20220331003484"
    assert entry["receipt_date"] == "2022-03-31"
    assert entry["business_year"] == 2022
    assert isinstance(entry["business_year"], int)
    assert entry["report_code"] == "11011"
    assert entry["fs_div"] == "CFS"


def test_export_financials_saves_both_cfs_and_ofs_when_cfs_empty(monkeypatch, tmp_path):
    candidate = fp.ReportCandidate(
        corp_code="00469799",
        financial_rcept_no="20220331003484",
        business_year="2022",
        report_code="11011",
        as_of_date=date(2022, 6, 3),
        fs_div="OFS",
        warnings=["CFS_NOT_FOUND"],
    )
    monkeypatch.setattr(fp, "select_latest_financial_report", lambda *a: candidate)

    calls = []

    def fake_financials_raw(corp_code, business_year, report_code, fs_div):
        calls.append(fs_div)
        return _json_bytes({"status": "000" if fs_div == "OFS" else "013", "list": []})

    monkeypatch.setattr(dart_client, "fetch_financials_raw", fake_financials_raw)

    entries, statuses = hx.export_financials_for_disclosure(
        "00469799", date(2022, 6, 3), tmp_path
    )

    assert calls == ["CFS", "OFS"]
    assert statuses == {"CFS": "013", "OFS": "000"}
    assert {e["fs_div"] for e in entries} == {"CFS", "OFS"}
    assert (tmp_path / "financials" / "20220331003484-CFS.json").exists()
    assert (tmp_path / "financials" / "20220331003484-OFS.json").exists()


def test_export_document_reuses_download_document(monkeypatch, tmp_path):
    fake_zip = b"PK\x03\x04fake-zip"

    def fake_download_document(rcept_no, destination):
        from pathlib import Path

        dest = Path(destination)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / f"{rcept_no}.zip"
        path.write_bytes(fake_zip)
        return str(path)

    monkeypatch.setattr(dart_client, "download_document", fake_download_document)

    entry = hx.export_document("20220603000364", "00469799", tmp_path)

    assert entry["path"] == "documents/20220603000364.zip"
    assert entry["role"] == "document"
    assert entry["corp_code"] == "00469799"
    assert entry["sha256"] == hx._sha256_hex(fake_zip)
    assert entry["submission_ids"] == ["20220603000364"]


def test_export_document_returns_none_when_no_document_available(monkeypatch, tmp_path):
    # download_document가 None을 반환하는 경우(status 014, 실제 문서 없음) — manifest 항목을
    # 만들지 않고 조용히 건너뛰어야 한다 (파일 읽기 시도로 죽으면 안 됨).
    monkeypatch.setattr(dart_client, "download_document", lambda rcept_no, destination: None)

    entry = hx.export_document("20260710000001", "00126380", tmp_path)

    assert entry is None


def test_verify_no_api_key_leak_raises_when_key_present(tmp_path):
    (tmp_path / "leaky.json").write_text('{"crtfc_key": "test-secret-key"}', encoding="utf-8")

    with pytest.raises(hx.HandoffExportError):
        hx._verify_no_api_key_leak(tmp_path, "test-secret-key")


def test_verify_no_api_key_leak_passes_when_absent(tmp_path):
    (tmp_path / "clean.json").write_text('{"status": "000"}', encoding="utf-8")

    hx._verify_no_api_key_leak(tmp_path, "test-secret-key")  # 예외 없이 통과해야 함


def test_build_manifest_schema():
    manifest = hx.build_manifest("bundle-1", "2020-01-01", "2026-07-28", [{"path": "a"}])

    assert manifest["schema_version"] == "1.0"
    assert manifest["bundle_id"] == "bundle-1"
    assert manifest["source"] == "OpenDART"
    assert manifest["timezone"] == "Asia/Seoul"
    assert manifest["query"] == {"start_date": "2020-01-01", "end_date": "2026-07-28"}
    assert manifest["files"] == [{"path": "a"}]


def _patch_no_cb_activity(monkeypatch):
    empty_page = _json_bytes({"status": "013", "total_page": 0, "list": []})
    monkeypatch.setattr(dart_client, "fetch_disclosure_pages_raw", lambda *a: [empty_page])
    monkeypatch.setattr(
        dart_client, "fetch_cb_records_raw", lambda *a: _json_bytes({"status": "013", "list": []})
    )


def test_export_handoff_bundle_end_to_end_no_cb_activity(monkeypatch, tmp_path):
    """CB 관련 공시가 하나도 없는 '정상통제' 기업 시나리오 — 공시 페이지와 cb 응답만
    저장되고, 재무·문서는 없어야 한다."""
    _patch_no_cb_activity(monkeypatch)

    result = hx.export_handoff_bundle(
        [("00126380", "삼성전자")], "20200101", "20260728", str(tmp_path)
    )

    assert result.zip_path.exists()
    assert result.zip_path.name.startswith("signaldart-handoff-")
    assert result.manifest["query"] == {"start_date": "2020-01-01", "end_date": "2026-07-28"}

    with zipfile.ZipFile(result.zip_path) as zf:
        names = zf.namelist()
        manifest_name = next(n for n in names if n.endswith("handoff-manifest.yaml"))
        manifest = yaml.safe_load(zf.read(manifest_name))

    assert manifest["schema_version"] == "1.0"
    roles = {f["role"] for f in manifest["files"]}
    assert roles == {"disclosure_page", "cb_response"}
    assert all("crtfc_key" not in json.dumps(f) for f in manifest["files"])

    # collection-summary는 ZIP 밖 별도 파일이어야 하고, CB 활동이 없으므로 데이터 행은 0개
    assert result.collection_summary_path.exists()
    assert result.collection_summary_path.parent == tmp_path
    with result.collection_summary_path.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert rows == []


def test_export_handoff_bundle_with_cb_activity_includes_financials_and_documents(
    monkeypatch, tmp_path
):
    disclosure_item = {
        "rcept_no": "20220603000364",
        "rcept_dt": "20220603",
        "corp_code": "00469799",
        "report_nm": "[기재정정]주요사항보고서(전환사채권발행결정)",
    }
    page = _json_bytes({"status": "000", "total_page": 1, "list": [disclosure_item]})
    monkeypatch.setattr(dart_client, "fetch_disclosure_pages_raw", lambda *a: [page])
    monkeypatch.setattr(
        dart_client,
        "fetch_cb_records_raw",
        lambda *a: _json_bytes({"status": "000", "list": [disclosure_item]}),
    )

    candidate = fp.ReportCandidate(
        corp_code="00469799",
        financial_rcept_no="20220331003484",
        business_year="2022",
        report_code="11011",
        as_of_date=date(2022, 6, 3),
        fs_div="CFS",
    )
    monkeypatch.setattr(fp, "select_latest_financial_report", lambda *a: candidate)
    monkeypatch.setattr(
        dart_client,
        "fetch_financials_raw",
        lambda *a: _json_bytes({"status": "000", "list": []}),
    )

    def fake_download_document(rcept_no, destination):
        from pathlib import Path

        dest = Path(destination)
        dest.mkdir(parents=True, exist_ok=True)
        path = dest / f"{rcept_no}.zip"
        path.write_bytes(b"PK\x03\x04fake")
        return str(path)

    monkeypatch.setattr(dart_client, "download_document", fake_download_document)

    result = hx.export_handoff_bundle(
        [("00469799", "이엔플러스")], "20200101", "20260728", str(tmp_path)
    )

    with zipfile.ZipFile(result.zip_path) as zf:
        manifest_name = next(n for n in zf.namelist() if n.endswith("handoff-manifest.yaml"))
        manifest = yaml.safe_load(zf.read(manifest_name))

    roles = [f["role"] for f in manifest["files"]]
    assert "disclosure_page" in roles
    assert "cb_response" in roles
    assert "financial_rows" in roles
    assert "document" in roles

    with result.collection_summary_path.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    assert len(rows) == 1
    row = rows[0]
    assert row["corp_code"] == "00469799"
    assert row["corp_name"] == "이엔플러스"
    assert row["rcept_no"] == "20220603000364"
    assert row["is_correction"] == "True"
    assert row["cb_response_row_present"] == "True"
    assert row["document_zip_present"] == "True"
    assert row["document_status_014"] == "False"
    assert row["financial_cfs_present"] == "True"
    assert row["financial_cfs_status"] == "000"
    assert row["financial_ofs_present"] == "False"


def test_export_handoff_bundle_records_014_and_missing_cb_row_in_summary(monkeypatch, tmp_path):
    """cvbdIsDecsn 응답에 이 rcept_no가 없고(최신 정정으로 덮어써짐), 문서도 014인
    시나리오 — event_id를 만들지 않고, 있는 그대로 false로 기록해야 한다."""
    disclosure_item = {
        "rcept_no": "20220530000758",
        "rcept_dt": "20220530",
        "corp_code": "00469799",
        "report_nm": "주요사항보고서(전환사채권발행결정)",
    }
    page = _json_bytes({"status": "000", "total_page": 1, "list": [disclosure_item]})
    monkeypatch.setattr(dart_client, "fetch_disclosure_pages_raw", lambda *a: [page])
    # cvbdIsDecsn 응답에는 이 rcept_no가 없음 (다른, 더 최신 rcept_no만 있음)
    monkeypatch.setattr(
        dart_client,
        "fetch_cb_records_raw",
        lambda *a: _json_bytes({"status": "000", "list": [{"rcept_no": "20220603000364"}]}),
    )
    monkeypatch.setattr(
        fp,
        "select_latest_financial_report",
        lambda *a: (_ for _ in ()).throw(fp.FinancialDataUnavailableError("no candidate")),
    )
    monkeypatch.setattr(dart_client, "download_document", lambda rcept_no, destination: None)

    result = hx.export_handoff_bundle(
        [("00469799", "이엔플러스")], "20200101", "20260728", str(tmp_path)
    )

    with result.collection_summary_path.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    assert len(rows) == 1
    row = rows[0]
    assert row["cb_response_row_present"] == "False"
    assert row["document_zip_present"] == "False"
    assert row["document_status_014"] == "True"
    assert row["financial_cfs_present"] == "False"
    assert "NO_FINANCIAL_CANDIDATE" in row["warnings"]
