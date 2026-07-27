from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from signaldart.evidence import build_source_evidence_builder
from signaldart.schemas import (
    AnalysisContext,
    CBEvent,
    CBSubmissionSnapshot,
    CorrectionChangeVector,
    EvaluationStatus,
    FinancialLineage,
    FinancialSnapshot,
    SignalConfig,
    SourceLocation,
    WarningCode,
)
from tests.factories import event_factory, snapshot_factory


def signal_config() -> SignalConfig:
    return SignalConfig(
        f1_repeated_cb_event_count=2,
        f2_financing_to_assets_pct=Decimal("10"),
        f4_debt_ratio_increase_pp=Decimal("20"),
        f5_payment_date_abs_change_days=30,
        f5_amount_change_pct=Decimal("5"),
        f5_amount_change_krw=500_000_000,
        f5_purpose_reallocation_pct=Decimal("10"),
        f5_detect_maturity_change=True,
        f5_detect_conversion_period_change=True,
        f5_detect_option_change=True,
        f5_detect_collateral_change=True,
        f5_detect_counterparty_entity_change=True,
        f5_detect_withdrawal_or_cancellation=True,
    )


def financial_snapshot(**values: int | None) -> FinancialSnapshot:
    event = event_factory(correction_count=0)
    receipt = date(2026, 4, 1)
    location = SourceLocation(source_type="financial_api", source_submission_id="20260401000001", source_path="rows")
    lineages = []
    for concept, value in values.items():
        if value is None:
            continue
        prior = concept.endswith("_prior") or concept.endswith("_prior_cumulative")
        cumulative = "operating_cash_flow" in concept
        year = 2025 if prior else 2026
        lineages.append(FinancialLineage(
            concept=concept,
            account_id=f"ifrs-{concept}",
            account_nm=concept,
            amount_field=("frmtrm_amount" if prior else "thstrm_amount") if not cumulative else ("frmtrm_add_amount" if prior else "thstrm_add_amount"),
            raw_value=str(value), normalized_value=value, currency="KRW",
            source_submission_id="20260401000001", source_location=location,
            report_code="11013", fs_div="CFS", period_role="prior" if prior else "current",
            period_type="cumulative" if cumulative else "instant",
            period_start_date=date(year, 1, 1) if cumulative else None,
            period_end_date=date(year, 3, 31),
        ))
    return FinancialSnapshot(
        corp_code=event.corp_code, as_of_filing_date=event.latest_snapshot.receipt_date,
        financial_receipt_date=receipt, financial_submission_id="20260401000001",
        business_year=2026, report_code="11013", fs_div="CFS", currency="KRW",
        lineage=lineages, **values,
    )


def context(*, financial: FinancialSnapshot | None = None, recent_events=None, complete: bool = False) -> AnalysisContext:
    event = event_factory(correction_count=0)
    return AnalysisContext(
        run_id="run-signal", event=event, current_snapshot=event.latest_snapshot,
        financial_snapshot=financial, recent_events=recent_events or [],
        recent_event_count=len(recent_events or []), f1_history_complete=complete,
    )


def evaluate(ctx: AnalysisContext):
    from signaldart.signal_engine import evaluate_signals

    return evaluate_signals(ctx, build_source_evidence_builder(ctx), signal_config())


def signal(result, code: str):
    return next(item for item in result.signals if item.code == code)


def corrected_context(previous: CBSubmissionSnapshot, current: CBSubmissionSnapshot) -> AnalysisContext:
    from signaldart.signal_engine import build_change_vector

    event = CBEvent(
        event_id="evt-correction", corp_code="00126380",
        original_submission_id=previous.submission_id, latest_submission_id=current.submission_id,
        submission_ids=[previous.submission_id, current.submission_id], correction_count=1,
        status=current.status or "ACTIVE", latest_snapshot=current,
        snapshot_history=[previous, current],
    )
    provisional = CorrectionChangeVector(
        event_id=event.event_id, from_submission_id=previous.submission_id,
        to_submission_id=current.submission_id,
    )
    before_context = AnalysisContext(
        run_id="run-signal", event=event, current_snapshot=current,
        previous_snapshot=previous, change_vector=provisional,
    )
    evidence = build_source_evidence_builder(before_context)
    vector = build_change_vector(event.event_id, previous, current, evidence, signal_config())
    return before_context.model_copy(update={"change_vector": vector})


@pytest.mark.parametrize(("event_count", "expected"), [(1, "not_triggered"), (2, "triggered")])
def test_f1_distinct_event_boundary(event_count: int, expected: str) -> None:
    events = [event_factory(correction_count=0, event_id=f"evt-{index}", receipt_date=date(2026, 7, 10 - index), submission_prefix=f"202607{10-index:02d}0000") for index in range(event_count)]
    current = events[0]
    ctx = AnalysisContext(run_id="run-signal", event=current, current_snapshot=current.latest_snapshot, recent_events=events, recent_event_count=event_count, f1_history_complete=True)

    assert signal(evaluate(ctx), "F1").evaluation_status == expected


def test_f1_incomplete_history_is_not_evaluated() -> None:
    result = evaluate(context())

    assert signal(result, "F1").evaluation_status is EvaluationStatus.NOT_EVALUATED


@pytest.mark.parametrize(("assets", "expected"), [(100_000_000_000, "triggered"), (101_010_101_011, "not_triggered")])
def test_f2_uses_inclusive_ten_percent_boundary(assets: int, expected: str) -> None:
    result = evaluate(context(financial=financial_snapshot(assets_current=assets)))

    assert signal(result, "F2").evaluation_status == expected


@pytest.mark.parametrize("assets", [0, -1])
def test_f2_nonpositive_assets_is_not_evaluated_with_warning(assets: int) -> None:
    result = evaluate(context(financial=financial_snapshot(assets_current=assets)))

    assert signal(result, "F2").evaluation_status is EvaluationStatus.NOT_EVALUATED
    assert WarningCode.ASSETS_NON_POSITIVE in result.warning_codes


def test_f3_requires_both_matching_period_ocf_values_to_be_negative() -> None:
    result = evaluate(context(financial=financial_snapshot(operating_cash_flow_current_cumulative=-1, operating_cash_flow_prior_cumulative=-2)))

    assert signal(result, "F3").evaluation_status is EvaluationStatus.TRIGGERED


def test_f3_missing_prior_is_not_evaluated() -> None:
    result = evaluate(context(financial=financial_snapshot(operating_cash_flow_current_cumulative=-1)))

    assert signal(result, "F3").evaluation_status is EvaluationStatus.NOT_EVALUATED


@pytest.mark.parametrize(("current_liabilities", "expected"), [(119_900_000_000, "not_triggered"), (120_000_000_000, "triggered")])
def test_f4_uses_twenty_percentage_point_boundary(current_liabilities: int, expected: str) -> None:
    financial = financial_snapshot(liabilities_current=current_liabilities, equity_current=100_000_000_000, liabilities_prior=100_000_000_000, equity_prior=100_000_000_000)

    assert signal(evaluate(context(financial=financial)), "F4").evaluation_status == expected


def test_f4_nonpositive_equity_is_not_evaluated_with_warning() -> None:
    financial = financial_snapshot(liabilities_current=1, equity_current=0, liabilities_prior=1, equity_prior=1)
    result = evaluate(context(financial=financial))

    assert signal(result, "F4").evaluation_status is EvaluationStatus.NOT_EVALUATED
    assert WarningCode.EQUITY_NON_POSITIVE in result.warning_codes


def test_original_submission_f5_is_not_applicable_and_does_not_lower_quality() -> None:
    result = evaluate(context())

    assert signal(result, "F5").evaluation_status is EvaluationStatus.NOT_APPLICABLE
    assert result.data_quality.value == "PARTIAL"  # F1--F4 inputs remain unavailable.


def test_f5_material_change_remains_triggered_when_document_conflict_makes_quality_partial() -> None:
    previous = snapshot_factory("20260710000001")
    current = snapshot_factory("20260710000002")
    current = current.model_copy(update={"payment_date": date(2026, 8, 19)})
    ctx = corrected_context(previous, current).model_copy(
        update={"warning_codes": [WarningCode.STRUCTURED_DOCUMENT_CONFLICT]}
    )

    result = evaluate(ctx)

    assert signal(result, "F5").evaluation_status is EvaluationStatus.TRIGGERED
    assert result.data_quality.value == "PARTIAL"


def test_f5_metadata_only_correction_is_not_triggered() -> None:
    previous = snapshot_factory("20260710000001")
    current = snapshot_factory("20260710000002").model_copy(
        update={"counterparty_metadata": {"country": "US"}}
    )

    result = evaluate(corrected_context(previous, current))

    assert signal(result, "F5").evaluation_status is EvaluationStatus.NOT_TRIGGERED


def test_triggered_filing_and_financial_signals_receive_priority_review() -> None:
    financial = financial_snapshot(
        assets_current=100_000_000_000,
        operating_cash_flow_current_cumulative=-1,
        operating_cash_flow_prior_cumulative=-1,
    )

    result = evaluate(context(financial=financial))

    assert signal(result, "F2").evaluation_status is EvaluationStatus.TRIGGERED
    assert signal(result, "F3").evaluation_status is EvaluationStatus.TRIGGERED
    assert result.review_priority.value == "PRIORITY_REVIEW"
