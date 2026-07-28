from datetime import date

import pytest

from signaldart.financial_pipeline import (
    FinancialNormalizationError,
    build_financial_report_candidate,
    select_latest_financial_report,
)
from signaldart.schemas import CorrectionKind, DisclosureSummary, FinancialReportCandidate, WarningCode


def target() -> DisclosureSummary:
    return DisclosureSummary(
        submission_id="20260710000002", corp_code="00126380", corp_name="Example",
        receipt_date=date(2026, 7, 10), raw_report_name="전환사채권발행결정",
        normalized_type="convertible_bond_issuance_decision", is_correction=False,
        correction_kind=CorrectionKind.NONE,
    )


def candidate(submission_id: str, received: date, fs_div: str, *, year: int = 2026, report_code: str = "11013") -> FinancialReportCandidate:
    return FinancialReportCandidate(corp_code="00126380", receipt_date=received,
        financial_submission_id=submission_id, business_year=year, report_code=report_code,
        fs_div=fs_div, raw_rows_path=f"raw/{submission_id}-{fs_div}.json")


def test_financial_after_target_submission_is_excluded() -> None:
    selected = select_latest_financial_report([
        candidate("20260515000003", date(2026, 5, 15), "CFS"),
        candidate("20260711000004", date(2026, 7, 11), "CFS"),
    ], target())
    assert selected is not None
    assert selected.candidate.financial_submission_id == "20260515000003"


def test_latest_report_is_chosen_before_cfs_fallback() -> None:
    selected = select_latest_financial_report([
        candidate("older", date(2026, 3, 31), "CFS"),
        candidate("newer", date(2026, 5, 15), "OFS"),
    ], target())
    assert selected is not None
    assert selected.candidate.financial_submission_id == "newer"
    assert selected.candidate.fs_div == "OFS"
    assert selected.warnings == (WarningCode.CFS_NOT_FOUND,)


def test_cfs_wins_within_newest_report_group() -> None:
    selected = select_latest_financial_report([
        candidate("same-report", date(2026, 5, 15), "OFS"),
        candidate("same-report", date(2026, 5, 15), "CFS"),
    ], target())
    assert selected is not None
    assert selected.candidate.fs_div == "CFS"
    assert not selected.warnings


def test_no_as_of_candidate_returns_none() -> None:
    selected = select_latest_financial_report(
        [candidate("future", date(2026, 7, 11), "CFS")], target()
    )
    assert selected.candidate is None
    assert selected.warnings == (WarningCode.AS_OF_FINANCIAL_NOT_FOUND,)


def test_duplicate_division_in_report_group_is_rejected() -> None:
    with pytest.raises(ValueError, match="ambiguous"):
        select_latest_financial_report([
            candidate("same", date(2026, 5, 15), "CFS"),
            candidate("same", date(2026, 5, 15), "CFS"),
        ], target())


def test_other_company_is_not_an_as_of_candidate() -> None:
    other = FinancialReportCandidate(corp_code="99999999", receipt_date=date(2026, 7, 1),
        financial_submission_id="other", business_year=2026, report_code="11013",
        fs_div="CFS", raw_rows_path="raw/other.json")
    selected = select_latest_financial_report([other], target())
    assert selected.candidate is None
    assert selected.warnings == (WarningCode.AS_OF_FINANCIAL_NOT_FOUND,)


def test_newest_same_date_same_report_with_distinct_submission_ids_is_ambiguous() -> None:
    with pytest.raises(ValueError, match="ambiguous"):
        select_latest_financial_report([
            candidate("first", date(2026, 5, 15), "CFS"),
            candidate("second", date(2026, 5, 15), "OFS"),
        ], target())


def test_older_ambiguous_group_does_not_block_newer_clean_report() -> None:
    selected = select_latest_financial_report([
        candidate("older-first", date(2026, 5, 15), "CFS"),
        candidate("older-second", date(2026, 5, 15), "OFS"),
        candidate(
            "newer-clean",
            date(2026, 7, 1),
            "CFS",
            report_code="11012",
        ),
    ], target())
    assert selected.candidate is not None
    assert selected.candidate.financial_submission_id == "newer-clean"


def test_raw_financial_candidate_is_promoted_to_canonical_identifiers() -> None:
    normalized = build_financial_report_candidate(
        {
            "corp_code": "00126380",
            "rcept_dt": "20260515",
            "rcept_no": "20260515000003",
            "bsns_year": "2026",
            "reprt_code": "11013",
            "fs_div": "CFS",
            "raw_rows_path": "financial_rows/20260515000003-CFS.json",
        }
    )

    assert normalized.receipt_date == date(2026, 5, 15)
    assert normalized.financial_submission_id == "20260515000003"
    assert normalized.business_year == 2026
    assert not hasattr(normalized, "rcept_no")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("corp_code", "123"),
        ("rcept_dt", "2026-15-01"),
        ("rcept_no", ""),
        ("bsns_year", True),
        ("reprt_code", "11099"),
        ("fs_div", "BOTH"),
        ("raw_rows_path", ""),
    ],
)
def test_raw_financial_candidate_rejects_invalid_contract_values(
    field: str, value: object
) -> None:
    raw: dict[str, object] = {
        "corp_code": "00126380",
        "rcept_dt": "20260515",
        "rcept_no": "20260515000003",
        "bsns_year": "2026",
        "reprt_code": "11013",
        "fs_div": "CFS",
        "raw_rows_path": "financial_rows/20260515000003-CFS.json",
    }
    raw[field] = value

    with pytest.raises(FinancialNormalizationError):
        build_financial_report_candidate(raw)
