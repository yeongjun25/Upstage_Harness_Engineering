"""financial_pipeline.py에 대한 단위 테스트 (docs/spec.md 24 Task 5)."""

from datetime import date

import pytest

from signaldart import dart_client, financial_pipeline as fp


_TEST_MAPPING = {
    "assets": {"verified_account_ids": [], "fallback_names": ["자산총계"]},
    "liabilities": {"verified_account_ids": [], "fallback_names": ["부채총계"]},
    "equity": {"verified_account_ids": [], "fallback_names": ["자본총계"]},
    "operating_cash_flow": {"verified_account_ids": [], "fallback_names": ["영업활동현금흐름"]},
}


@pytest.fixture(autouse=True)
def _mapping(monkeypatch):
    monkeypatch.setattr(fp, "_load_account_mapping", lambda: _TEST_MAPPING)


def test_real_account_mapping_yaml_loads_expected_concepts():
    # 위 fixture가 _load_account_mapping을 monkeypatch로 교체했으므로, 원본 파일은
    # 직접 다시 읽어서 확인한다.
    import yaml

    with fp._ACCOUNT_MAPPING_PATH.open(encoding="utf-8") as f:
        real_mapping = yaml.safe_load(f)

    for concept in ("assets", "liabilities", "equity", "operating_cash_flow"):
        assert concept in real_mapping
        assert "fallback_names" in real_mapping[concept]


def test_excludes_reports_filed_after_as_of_date(monkeypatch):
    def fake_fetch_disclosures(corp_code, start_date, end_date):
        return [
            {"rcept_no": "1", "rcept_dt": "20260201", "report_nm": "사업보고서 (2025.12)"},
            # as_of_date 이후 접수 -> 제외되어야 함
            {"rcept_no": "2", "rcept_dt": "20260801", "report_nm": "반기보고서 (2026.06)"},
        ]

    monkeypatch.setattr(dart_client, "fetch_disclosures", fake_fetch_disclosures)
    monkeypatch.setattr(dart_client, "fetch_financials", lambda *a, **k: [{"dummy": True}])

    candidate = fp.select_latest_financial_report("00126380", date(2026, 7, 10))

    assert candidate.financial_rcept_no == "1"
    assert candidate.business_year == "2025"
    assert candidate.report_code == "11011"


def test_selects_cfs_when_available(monkeypatch):
    monkeypatch.setattr(
        dart_client,
        "fetch_disclosures",
        lambda *a, **k: [{"rcept_no": "1", "rcept_dt": "20260201", "report_nm": "사업보고서 (2025.12)"}],
    )

    def fake_fetch_financials(corp_code, business_year, report_code, fs_div):
        assert fs_div == "CFS"
        return [{"account_nm": "자산총계", "sj_div": "BS", "thstrm_amount": "1000"}]

    monkeypatch.setattr(dart_client, "fetch_financials", fake_fetch_financials)

    candidate = fp.select_latest_financial_report("00126380", date(2026, 7, 10))

    assert candidate.fs_div == "CFS"
    assert candidate.warnings == []


def test_falls_back_to_ofs_with_warning_when_cfs_missing(monkeypatch):
    monkeypatch.setattr(
        dart_client,
        "fetch_disclosures",
        lambda *a, **k: [{"rcept_no": "1", "rcept_dt": "20260201", "report_nm": "사업보고서 (2025.12)"}],
    )
    monkeypatch.setattr(dart_client, "fetch_financials", lambda *a, **k: [])

    candidate = fp.select_latest_financial_report("00126380", date(2026, 7, 10))

    assert candidate.fs_div == "OFS"
    assert "CFS_NOT_FOUND" in candidate.warnings


def test_no_candidate_reports_raises():
    def fake_fetch_disclosures(corp_code, start_date, end_date):
        return [{"rcept_no": "1", "rcept_dt": "20260201", "report_nm": "전환사채권발행결정"}]

    import unittest.mock

    with unittest.mock.patch.object(dart_client, "fetch_disclosures", fake_fetch_disclosures):
        with pytest.raises(fp.FinancialDataUnavailableError):
            fp.select_latest_financial_report("00126380", date(2026, 7, 10))


def _candidate(fs_div="CFS", report_code="11012"):
    return fp.ReportCandidate(
        corp_code="00126380",
        financial_rcept_no="20260201000001",
        business_year="2026",
        report_code=report_code,
        as_of_date=date(2026, 7, 10),
        fs_div=fs_div,
    )


def test_build_snapshot_works_with_real_shaped_rows_without_fs_div_field():
    # 2026-07-28 실제 fnlttSinglAcntAll.json 응답으로 확인: 각 행에는 fs_div 필드가 없다
    # (fs_div는 요청 파라미터일 뿐 응답에 echo되지 않는다). docs/spec.md 15.4의
    # "CFS와 OFS를 섞는 비교는 거부한다"는 이제 build_financial_snapshot의 docstring에
    # 적힌 호출 규약(raw_rows는 fetch_financials(..., candidate.fs_div) 한 번의 결과여야
    # 함)으로 지키며, 행 단위 필터로는 지킬 수 없다 — 응답에 그 정보가 없기 때문이다.
    rows = [
        {"sj_div": "BS", "account_id": "ifrs-full_Assets", "account_nm": "자산총계", "thstrm_amount": "1000"},
    ]

    snapshot = fp.build_financial_snapshot(rows, _candidate(fs_div="CFS"))

    assert snapshot.total_assets == 1000
    assert snapshot.fs_div == "CFS"


def test_build_snapshot_uses_cumulative_ocf_fields_for_quarterly_report():
    # 2026-07-28 실제 OpenDART 응답으로 확인 (이엔플러스 반기·3분기보고서): 당기는
    # thstrm_amount, 전기 동일기간 비교는 frmtrm_q_amount를 쓴다. spec.md 15.6이 적은
    # thstrm_add_amount/frmtrm_add_amount 필드는 실제로 존재하지 않았다.
    rows = [
        {
            "sj_div": "CF",
            "account_nm": "영업활동현금흐름",
            "thstrm_amount": "500",
            "frmtrm_q_amount": "-200",
        }
    ]

    snapshot = fp.build_financial_snapshot(rows, _candidate(report_code="11012"))

    assert snapshot.operating_cash_flow_current == 500
    assert snapshot.operating_cash_flow_prior == -200


def test_build_snapshot_uses_plain_fields_for_annual_report():
    rows = [
        {
            "sj_div": "CF",
            "account_nm": "영업활동현금흐름",
            "thstrm_amount": "999",
            "frmtrm_amount": "888",
        }
    ]

    snapshot = fp.build_financial_snapshot(rows, _candidate(report_code="11011"))

    assert snapshot.operating_cash_flow_current == 999
    assert snapshot.operating_cash_flow_prior == 888


def test_build_snapshot_missing_account_stays_none_not_zero():
    snapshot = fp.build_financial_snapshot([], _candidate())

    assert snapshot.total_assets is None
    assert "MISSING_ACCOUNT_assets" in snapshot.warnings
    assert snapshot.total_liabilities is None
    assert snapshot.total_equity is None


def test_build_snapshot_flags_non_positive_equity():
    rows = [
        {"sj_div": "BS", "account_nm": "자본총계", "thstrm_amount": "-500"},
    ]

    snapshot = fp.build_financial_snapshot(rows, _candidate())

    assert snapshot.total_equity == -500
    assert "NON_POSITIVE_EQUITY" in snapshot.warnings
