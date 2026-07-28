"""disclosure_pipeline.py에 대한 단위 테스트 (docs/spec.md 24 Task 3)."""

import pytest

from signaldart import disclosure_pipeline as dp
from signaldart.schemas import CBSubmissionSnapshot, DisclosureSummary


# docs/spec.md 24 Task 3 "테스트 입력" 표
@pytest.mark.parametrize(
    "report_name, expected_included, expected_is_correction",
    [
        ("전환사채권발행결정", True, False),
        ("[기재정정]전환사채권발행결정", True, True),
        ("[첨부정정] 전환사채권 발행결정", True, True),
        ("유상증자결정", False, False),
        ("주요사항보고서", False, False),
        # 2026-07-28 실제 OpenDART 데이터로 확인 (이엔플러스, rcept_no 20221205000341 등):
        # report_nm이 "전환사채권발행결정" 단독이 아니라 이 형태로 온다.
        ("주요사항보고서(전환사채권발행결정)", True, False),
        ("[기재정정]주요사항보고서(전환사채권발행결정)", True, True),
    ],
)
def test_cb_filter_and_correction_detection(report_name, expected_included, expected_is_correction):
    assert dp.is_cb_disclosure(report_name) is expected_included
    if expected_included:
        assert dp.is_correction_report(report_name) is expected_is_correction


def test_filter_cb_submissions_keeps_only_cb_reports():
    raw_disclosures = [
        {"rcept_no": "1", "report_nm": "전환사채권발행결정"},
        {"rcept_no": "2", "report_nm": "[기재정정]전환사채권발행결정"},
        {"rcept_no": "3", "report_nm": "유상증자결정"},
        {"rcept_no": "4", "report_nm": "주요사항보고서"},
    ]

    filtered = dp.filter_cb_submissions(raw_disclosures)

    assert [item["rcept_no"] for item in filtered] == ["1", "2"]


def test_normalize_disclosure_builds_expected_summary():
    raw = {
        "rcept_no": "20260710000002",
        "corp_code": "00126380",
        "corp_name": "테스트기업",
        "rcept_dt": "20260710",
        "report_nm": "[기재정정]전환사채권발행결정",
    }

    summary = dp.normalize_disclosure(raw)

    assert summary == DisclosureSummary(
        submission_id="20260710000002",
        corp_code="00126380",
        corp_name="테스트기업",
        receipt_date="2026-07-10",
        raw_report_name="[기재정정]전환사채권발행결정",
        is_correction=True,
    )


def test_normalize_disclosure_rejects_non_cb_report():
    raw = {
        "rcept_no": "1",
        "corp_code": "00126380",
        "corp_name": "테스트기업",
        "rcept_dt": "20260710",
        "report_nm": "유상증자결정",
    }

    with pytest.raises(ValueError):
        dp.normalize_disclosure(raw)


def test_build_cb_snapshot_parses_amounts_dates_and_purposes():
    submission = DisclosureSummary(
        submission_id="20260710000001",
        corp_code="00126380",
        corp_name="테스트기업",
        receipt_date="2026-07-01",
        raw_report_name="전환사채권발행결정",
        is_correction=False,
    )
    raw = {
        "bd_tm": "10",
        "bd_fta": "15,000,000,000",
        "pymd": "20260701",
        "bd_mtd": "20290701",
        "cv_prc": "5,000",
        "cvrqpd_bgd": "20270701",
        "cvrqpd_edd": "-",
        "bddd": "20260620",
        "fdpp_op": "7,000,000,000",
        "fdpp_dtrp": "3,000,000,000",
        "fdpp_fclt": "-",
        "fdpp_bsninh": "",
        "fdpp_ocsa": None,
        "fdpp_etc": "5,000,000,000",
    }

    snapshot = dp.build_cb_snapshot(raw, submission)

    assert snapshot == CBSubmissionSnapshot(
        submission_id="20260710000001",
        corp_code="00126380",
        bond_round="10",
        amount_krw=15_000_000_000,
        payment_date="2026-07-01",
        maturity_date="2029-07-01",
        conversion_price_krw=5000,
        conversion_start_date="2027-07-01",
        conversion_end_date=None,
        board_decision_date="2026-06-20",
        use_of_proceeds={
            "operating_krw": 7_000_000_000,
            "debt_repayment_krw": 3_000_000_000,
            "other_krw": 5_000_000_000,
        },
    )


def test_build_cb_snapshot_parses_real_opendart_korean_date_format():
    # 2026-07-28 실제 OpenDART 응답 (이엔플러스, rcept_no 20220603000364) 그대로.
    submission = DisclosureSummary(
        submission_id="20220603000364",
        corp_code="00469799",
        corp_name="이엔플러스",
        receipt_date="2022-06-03",
        raw_report_name="주요사항보고서(전환사채권발행결정)",
        is_correction=False,
    )
    raw = {
        "rcept_no": "20220603000364",
        "bddd": "2022년 05월 30일",
        "bd_tm": "20",
        "bd_fta": "5,500,000,000",
        "fdpp_ocsa": "5,500,000,000",
        "fdpp_fclt": "-",
        "fdpp_bsninh": "-",
        "fdpp_op": "-",
        "fdpp_dtrp": "-",
        "fdpp_etc": "-",
        "cv_prc": "3,790",
        "bd_mtd": "2025년 06월 03일",
        "cvrqpd_bgd": "2023년 06월 03일",
        "cvrqpd_edd": "2025년 05월 02일",
        "pymd": "2022년 06월 03일",
    }

    snapshot = dp.build_cb_snapshot(raw, submission)

    assert snapshot.board_decision_date == "2022-05-30"
    assert snapshot.payment_date == "2022-06-03"
    assert snapshot.maturity_date == "2025-06-03"
    assert snapshot.conversion_start_date == "2023-06-03"
    assert snapshot.conversion_end_date == "2025-05-02"
    assert snapshot.amount_krw == 5_500_000_000
    assert snapshot.conversion_price_krw == 3790
    assert snapshot.use_of_proceeds == {"other_securities_krw": 5_500_000_000}


def test_build_cb_snapshot_rejects_mismatched_rcept_no():
    submission = DisclosureSummary(
        submission_id="20260710000001",
        corp_code="00126380",
        corp_name="테스트기업",
        receipt_date="2026-07-01",
        raw_report_name="전환사채권발행결정",
        is_correction=False,
    )
    raw = {"rcept_no": "20260710000099", "bd_fta": "1,000"}

    with pytest.raises(ValueError):
        dp.build_cb_snapshot(raw, submission)


def test_build_cb_snapshot_missing_amount_stays_none_not_zero():
    submission = DisclosureSummary(
        submission_id="1",
        corp_code="00126380",
        corp_name="테스트기업",
        receipt_date="2026-07-01",
        raw_report_name="전환사채권발행결정",
        is_correction=False,
    )
    raw = {"bd_fta": "-"}

    snapshot = dp.build_cb_snapshot(raw, submission)

    assert snapshot.amount_krw is None


def test_requires_original_document_true_when_critical_field_missing():
    incomplete = CBSubmissionSnapshot(
        submission_id="1", corp_code="00126380", amount_krw=None
    )
    assert dp.requires_original_document(incomplete) is True


def test_requires_original_document_false_when_critical_fields_present():
    complete = CBSubmissionSnapshot(
        submission_id="1",
        corp_code="00126380",
        amount_krw=15_000_000_000,
        payment_date="2026-07-01",
        maturity_date="2029-07-01",
        conversion_price_krw=5000,
        board_decision_date="2026-06-20",
    )
    assert dp.requires_original_document(complete) is False
