from datetime import date
from pathlib import Path

import pytest

from signaldart.financial_pipeline import (
    build_financial_snapshot,
    load_account_mapping,
    select_latest_financial_report,
)
from signaldart.schemas import CorrectionKind, DisclosureSummary, FinancialReportCandidate, WarningCode


ROOT = Path(__file__).parents[1]


def target() -> DisclosureSummary:
    return DisclosureSummary(
        submission_id="20260710000002", corp_code="00126380", corp_name="Example",
        receipt_date=date(2026, 7, 10), raw_report_name="전환사채권발행결정",
        normalized_type="convertible_bond_issuance_decision", is_correction=False,
        correction_kind=CorrectionKind.NONE,
    )


def chosen(report_code: str = "11012"):
    annual = report_code == "11011"
    candidate = FinancialReportCandidate(corp_code="00126380", receipt_date=date(2026, 4, 1) if annual else date(2026, 7, 1),
        financial_submission_id="20260401000001" if annual else "20260701000001", business_year=2025 if annual else 2026, report_code=report_code,
        fs_div="CFS", raw_rows_path="raw/financial.json")
    selected = select_latest_financial_report([candidate], target())
    assert selected is not None
    return selected


def row(account_id: str, account_nm: str, **values: object) -> dict[str, object]:
    return {"account_id": account_id, "account_nm": account_nm, "currency": "KRW", "fs_div": "CFS", **values}


def test_repository_mapping_contains_real_verified_account_ids() -> None:
    """Removing an API-verified ID must force review instead of silent fallback."""
    mapping = load_account_mapping(ROOT / "references" / "account-mapping.yaml")
    expected = {
        "assets": "ifrs-full_Assets",
        "liabilities": "ifrs-full_Liabilities",
        "equity": "ifrs-full_Equity",
        "operating_cash_flow": "ifrs-full_CashFlowsFromUsedInOperatingActivities",
    }

    assert {
        concept: mapping[concept].account_ids
        for concept in expected
    } == {
        concept: [account_id]
        for concept, account_id in expected.items()
    }


def test_verified_account_id_beats_name_fallback(tmp_path: Path) -> None:
    mapping_path = tmp_path / "mapping.yaml"
    mapping_path.write_text("""assets:\n  verified_account_ids: [verified-assets]\n  fallback_names: [자산총계]\nliabilities:\n  verified_account_ids: []\n  fallback_names: [부채총계]\nequity:\n  verified_account_ids: []\n  fallback_names: [자본총계]\noperating_cash_flow:\n  verified_account_ids: []\n  fallback_names: [영업활동현금흐름]\ncash_and_cash_equivalents:\n  verified_account_ids: []\n  fallback_names: [현금및현금성자산]\n""", encoding="utf-8")
    snapshot = build_financial_snapshot([
        row("verified-assets", "기타", thstrm_amount="100", frmtrm_amount="90"),
        row("other", "자산총계", thstrm_amount="999", frmtrm_amount="900"),
    ], chosen(), target(), load_account_mapping(mapping_path))
    assert snapshot.assets_current == 100
    assert snapshot.assets_current != 999


def test_interim_ocf_uses_cumulative_fields() -> None:
    snapshot = build_financial_snapshot([
        row("ocf", "영업활동현금흐름", thstrm_amount="-3500000000",
            frmtrm_amount="-2", frmtrm_q_amount="-1200000000"),
    ], chosen(), target(), load_account_mapping(ROOT / "references" / "account-mapping.yaml"))
    assert snapshot.operating_cash_flow_current_cumulative == -3_500_000_000
    assert snapshot.operating_cash_flow_prior_cumulative == -1_200_000_000


def test_nonannual_ocf_uses_actual_opendart_fields() -> None:
    """Real quarterly rows use thstrm_amount and frmtrm_q_amount."""
    snapshot = build_financial_snapshot([
        row(
            "ifrs-full_CashFlowsFromUsedInOperatingActivities",
            "영업활동현금흐름",
            thstrm_amount="-10",
            frmtrm_q_amount="-9",
        ),
    ], chosen("11012"), target(), load_account_mapping(ROOT / "references" / "account-mapping.yaml"))

    assert snapshot.operating_cash_flow_current_cumulative == -10
    assert snapshot.operating_cash_flow_prior_cumulative == -9
    assert [item.amount_field for item in snapshot.lineage] == [
        "thstrm_amount",
        "frmtrm_q_amount",
    ]


def test_ambiguous_name_fallback_is_a_warning_not_a_guess() -> None:
    snapshot = build_financial_snapshot([
        row("one", "자산총계", thstrm_amount="1", frmtrm_amount="1"),
        row("two", "자산총계", thstrm_amount="2", frmtrm_amount="2"),
    ], chosen(), target(), load_account_mapping(ROOT / "references" / "account-mapping.yaml"))
    assert snapshot.assets_current is None
    assert WarningCode.REQUIRED_ACCOUNT_NOT_FOUND in snapshot.warnings


def test_non_krw_is_not_converted() -> None:
    bad = row("asset", "자산총계", thstrm_amount="100", frmtrm_amount="90")
    bad["currency"] = "USD"
    snapshot = build_financial_snapshot([bad], chosen(), target(), load_account_mapping(ROOT / "references" / "account-mapping.yaml"))
    assert snapshot.assets_current is None
    assert WarningCode.UNSUPPORTED_CURRENCY in snapshot.warnings


def test_annual_ocf_uses_non_additive_fields_and_standard_periods() -> None:
    snapshot = build_financial_snapshot([
        row("ocf", "영업활동현금흐름", thstrm_amount="-11", frmtrm_amount="-22",
            frmtrm_q_amount="-2"),
    ], chosen("11011"), target(), load_account_mapping(ROOT / "references" / "account-mapping.yaml"))
    assert snapshot.operating_cash_flow_current_cumulative == -11
    assert snapshot.operating_cash_flow_prior_cumulative == -22
    current = next(item for item in snapshot.lineage if item.concept == "operating_cash_flow_current_cumulative")
    prior = next(item for item in snapshot.lineage if item.concept == "operating_cash_flow_prior_cumulative")
    assert (current.period_start_date, current.period_end_date) == (date(2025, 1, 1), date(2025, 12, 31))
    assert (prior.period_start_date, prior.period_end_date) == (date(2024, 1, 1), date(2024, 12, 31))


def test_zero_is_preserved_with_precise_lineage() -> None:
    snapshot = build_financial_snapshot([
        row("asset", "자산총계", thstrm_amount="0", frmtrm_amount="1"),
    ], chosen(), target(), load_account_mapping(ROOT / "references" / "account-mapping.yaml"))
    assert snapshot.assets_current == 0
    lineage = next(item for item in snapshot.lineage if item.concept == "assets_current")
    assert lineage.raw_value == "0"
    assert lineage.source_submission_id == "20260701000001"
    assert lineage.source_location.source_path == "raw/financial.json#/list/0"
    assert lineage.report_code == "11012"
    assert lineage.fs_div == "CFS"


def test_mixed_statement_rows_are_rejected() -> None:
    with pytest.raises(ValueError, match="mix CFS and OFS"):
        build_financial_snapshot([
            row("asset", "자산총계", thstrm_amount="1", frmtrm_amount="1", fs_div="OFS"),
        ], chosen(), target(), load_account_mapping(ROOT / "references" / "account-mapping.yaml"))


def test_row_without_statement_division_is_rejected() -> None:
    with pytest.raises(ValueError, match="statement division"):
        build_financial_snapshot([
            {"account_id": "asset", "account_nm": "자산총계", "currency": "KRW", "thstrm_amount": "1"},
        ], chosen(), target(), load_account_mapping(ROOT / "references" / "account-mapping.yaml"))


@pytest.mark.parametrize("duplicate_key", ["verified_account_ids", "fallback_names"])
def test_mapping_rejects_cross_concept_duplicates(tmp_path: Path, duplicate_key: str) -> None:
    shared_id = "shared" if duplicate_key == "verified_account_ids" else ""
    shared_name = "공유계정" if duplicate_key == "fallback_names" else ""
    mapping_path = tmp_path / "mapping.yaml"
    mapping_path.write_text(f"""assets:
  verified_account_ids: [{shared_id}]
  fallback_names: [{shared_name or '자산총계'}]
liabilities:
  verified_account_ids: [{shared_id}]
  fallback_names: [{shared_name or '부채총계'}]
equity:
  verified_account_ids: []
  fallback_names: [자본총계]
operating_cash_flow:
  verified_account_ids: []
  fallback_names: [영업활동현금흐름]
cash_and_cash_equivalents:
  verified_account_ids: []
  fallback_names: [현금및현금성자산]
""", encoding="utf-8")
    with pytest.raises(ValueError, match="reused across concepts"):
        load_account_mapping(mapping_path)


def test_no_candidate_builds_no_snapshot_and_preserves_boundary_warning() -> None:
    selection = select_latest_financial_report([], target())
    snapshot = build_financial_snapshot(
        [], selection, target(), load_account_mapping(ROOT / "references" / "account-mapping.yaml")
    )
    assert snapshot is None
    assert selection.warnings == (WarningCode.AS_OF_FINANCIAL_NOT_FOUND,)


def test_interim_balance_prior_is_year_end_while_prior_ocf_is_same_period() -> None:
    snapshot = build_financial_snapshot([
        row("liability", "부채총계", thstrm_amount="100", frmtrm_amount="90"),
        row("ocf", "영업활동현금흐름", thstrm_amount="-10", frmtrm_q_amount="-9"),
    ], chosen("11012"), target(), load_account_mapping(ROOT / "references" / "account-mapping.yaml"))
    current_balance = next(item for item in snapshot.lineage if item.concept == "liabilities_current")
    prior_balance = next(item for item in snapshot.lineage if item.concept == "liabilities_prior")
    prior_ocf = next(item for item in snapshot.lineage if item.concept == "operating_cash_flow_prior_cumulative")
    assert current_balance.period_end_date == date(2026, 6, 30)
    assert prior_balance.period_end_date == date(2025, 12, 31)
    assert (prior_ocf.period_start_date, prior_ocf.period_end_date) == (date(2025, 1, 1), date(2025, 6, 30))
