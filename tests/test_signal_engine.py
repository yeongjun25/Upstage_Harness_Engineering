from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from signaldart.evidence import EvidenceBuilder, build_source_evidence_builder
from signaldart.signal_engine import build_change_vector, evaluate_signals
from signaldart.schemas import (
    AnalysisContext,
    AnalysisScope,
    CBEvent,
    CBSubmissionSnapshot,
    CorrectionChangeVector,
    DataQuality,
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
            period_end_date=date(year, 3, 31) if not prior or cumulative else date(year, 12, 31),
        ))
    return FinancialSnapshot(
        corp_code=event.corp_code, as_of_filing_date=event.latest_snapshot.receipt_date,
        financial_receipt_date=receipt, financial_submission_id="20260401000001",
        business_year=2026, report_code="11013", fs_div="CFS", currency="KRW",
        lineage=lineages, **values,
    )


def context(
    *, financial: FinancialSnapshot | None = None, recent_events=None,
    complete: bool = False, scope: AnalysisScope = AnalysisScope.WATCHLIST,
    corp_name: str = "Example Corp",
) -> AnalysisContext:
    event = event_factory(correction_count=0)
    return AnalysisContext(
        run_id="run-signal", scope=scope, corp_name=corp_name,
        event=event, current_snapshot=event.latest_snapshot,
        financial_snapshot=financial, recent_events=recent_events or [],
        recent_event_count=len(recent_events or []), f1_history_complete=complete,
    )


def evaluate(ctx: AnalysisContext):
    evidence = build_source_evidence_builder(ctx)
    if ctx.previous_snapshot is not None:
        vector = build_change_vector(
            ctx.event.event_id,
            ctx.previous_snapshot,
            ctx.current_snapshot,
            evidence,
            signal_config(),
        )
        ctx = ctx.model_copy(update={"change_vector": vector})
    return evaluate_signals(ctx, evidence, signal_config())


def signal(result, code: str):
    return next(item for item in result.signals if item.code == code)


def corrected_context(previous: CBSubmissionSnapshot, current: CBSubmissionSnapshot) -> AnalysisContext:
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
        run_id="run-signal", scope=AnalysisScope.WATCHLIST, corp_name="Example Corp",
        event=event, current_snapshot=current,
        previous_snapshot=previous, change_vector=provisional,
    )
    evidence = build_source_evidence_builder(before_context)
    vector = build_change_vector(event.event_id, previous, current, evidence, signal_config())
    return before_context.model_copy(update={"change_vector": vector})


def complete_purpose(
    snapshot: CBSubmissionSnapshot, facility: int, operating: int
) -> CBSubmissionSnapshot:
    payload = snapshot.model_dump()
    values = {
        "use_of_proceeds.facility_krw": facility,
        "use_of_proceeds.business_acquisition_krw": 0,
        "use_of_proceeds.operating_krw": operating,
        "use_of_proceeds.debt_repayment_krw": 0,
        "use_of_proceeds.other_securities_acquisition_krw": 0,
        "use_of_proceeds.other_krw": 0,
    }
    for path, value in values.items():
        _, field = path.split(".")
        payload["use_of_proceeds"][field] = value
        payload["field_presence"][path] = True
        payload["sources"][path] = SourceLocation(
            source_type="dart_api",
            source_submission_id=snapshot.submission_id,
            source_path=f"cb.{path}",
        ).model_dump()
    return CBSubmissionSnapshot.model_validate(payload)


def without_field(
    snapshot: CBSubmissionSnapshot, path: str
) -> CBSubmissionSnapshot:
    payload = snapshot.model_dump()
    root, field = path.split(".")
    payload[root][field] = None
    payload["field_presence"][path] = False
    payload["sources"].pop(path)
    return CBSubmissionSnapshot.model_validate(payload)


@pytest.mark.parametrize(("event_count", "expected"), [(1, "not_triggered"), (2, "triggered")])
def test_f1_distinct_event_boundary(event_count: int, expected: str) -> None:
    events = [event_factory(correction_count=0, event_id=f"evt-{index}", receipt_date=date(2026, 7, 10 - index), submission_prefix=f"202607{10-index:02d}0000") for index in range(event_count)]
    current = events[0]
    ctx = AnalysisContext(
        run_id="run-signal", scope=AnalysisScope.WATCHLIST, corp_name="Example Corp",
        event=current, current_snapshot=current.latest_snapshot,
        recent_events=events, recent_event_count=event_count, f1_history_complete=True,
    )

    assert signal(evaluate(ctx), "F1").evaluation_status == expected


def test_f1_incomplete_history_is_not_evaluated() -> None:
    result = evaluate(context())

    assert signal(result, "F1").evaluation_status is EvaluationStatus.NOT_EVALUATED


def test_f1_threshold_is_fixed_to_the_approved_two_events() -> None:
    with pytest.raises(ValueError):
        SignalConfig.model_validate(
            {**signal_config().model_dump(), "f1_repeated_cb_event_count": 1}
        )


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


@pytest.mark.parametrize(("current_ocf", "prior_ocf"), [(0, -1), (-1, 0), (1, -1), (-1, 1)])
def test_f3_zero_or_positive_period_is_not_triggered(current_ocf: int, prior_ocf: int) -> None:
    result = evaluate(context(financial=financial_snapshot(
        operating_cash_flow_current_cumulative=current_ocf,
        operating_cash_flow_prior_cumulative=prior_ocf,
    )))

    assert signal(result, "F3").evaluation_status is EvaluationStatus.NOT_TRIGGERED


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


def test_f5_symmetric_missing_purpose_component_is_not_evaluated() -> None:
    previous = without_field(
        complete_purpose(snapshot_factory("20260710000001"), 500, 500),
        "use_of_proceeds.other_krw",
    )
    current = without_field(
        complete_purpose(snapshot_factory("20260710000002"), 600, 400),
        "use_of_proceeds.other_krw",
    )

    result = evaluate(corrected_context(previous, current))

    assert signal(result, "F5").evaluation_status is EvaluationStatus.NOT_EVALUATED
    assert result.data_quality is DataQuality.PARTIAL


def test_f5_nonpositive_purpose_total_preserves_trigger_but_lowers_quality() -> None:
    previous = complete_purpose(snapshot_factory("20260710000001"), 0, 0)
    current = complete_purpose(snapshot_factory("20260710000002"), 1, 0)
    ctx = corrected_context(previous, current)
    ctx = ctx.model_copy(
        update={
            "financial_snapshot": financial_snapshot(
                assets_current=100_000_000_000,
                operating_cash_flow_current_cumulative=1,
                operating_cash_flow_prior_cumulative=1,
                liabilities_current=100,
                equity_current=100,
                liabilities_prior=100,
                equity_prior=100,
            ),
            "recent_events": [ctx.event],
            "recent_event_count": 1,
            "f1_history_complete": True,
        }
    )

    result = evaluate(ctx)

    assert signal(result, "F5").evaluation_status is EvaluationStatus.TRIGGERED
    assert result.data_quality is DataQuality.PARTIAL


def test_f5_one_sided_required_field_is_not_evaluated() -> None:
    previous = snapshot_factory("20260710000001")
    payload = snapshot_factory("20260710000002").model_dump()
    payload["payment_date"] = None
    payload["field_presence"]["payment_date"] = False
    payload["sources"].pop("payment_date")
    current = CBSubmissionSnapshot.model_validate(payload)

    result = evaluate(corrected_context(previous, current))

    assert signal(result, "F5").evaluation_status is EvaluationStatus.NOT_EVALUATED
    assert result.data_quality is DataQuality.PARTIAL


def test_f5_known_material_change_wins_over_incomplete_comparison_but_stays_partial() -> None:
    previous = snapshot_factory("20260710000001")
    payload = snapshot_factory("20260710000002").model_dump()
    payload["payment_date"] = None
    payload["field_presence"]["payment_date"] = False
    payload["sources"].pop("payment_date")
    payload["amount_krw"] = 9_500_000_000
    current = CBSubmissionSnapshot.model_validate(payload)

    result = evaluate(corrected_context(previous, current))

    assert signal(result, "F5").evaluation_status is EvaluationStatus.TRIGGERED
    assert result.data_quality is DataQuality.PARTIAL


def test_f5_material_change_with_no_diff_cannot_hide_behind_another_valid_chain() -> None:
    previous = snapshot_factory("20260710000001")
    current = snapshot_factory("20260710000002").model_copy(
        update={
            "amount_krw": 9_000_000_000,
            "payment_date": date(2026, 8, 20),
        }
    )
    context_with_vector = corrected_context(previous, current)
    evidence = build_source_evidence_builder(context_with_vector)
    vector = build_change_vector(
        context_with_vector.event.event_id,
        previous,
        current,
        evidence,
        signal_config(),
    )
    changes = [
        change.model_copy(update={"evidence_ids": []})
        if change.field == "payment_date"
        else change
        for change in vector.changes
    ]
    incomplete_vector = vector.model_copy(
        update={
            "changes": changes,
            "evidence_ids": sorted(
                {
                    evidence_id
                    for change in changes
                    for evidence_id in change.evidence_ids
                }
            ),
        }
    )
    context_with_vector = context_with_vector.model_copy(
        update={"change_vector": incomplete_vector}
    )

    result = evaluate_signals(context_with_vector, evidence, signal_config())

    assert signal(result, "F5").evaluation_status is EvaluationStatus.TRIGGERED
    assert result.data_quality is DataQuality.FAILED
    assert WarningCode.EVIDENCE_COVERAGE_MISSING in result.warning_codes


def test_known_material_f5_incompleteness_alone_lowers_complete_inputs_to_partial() -> None:
    previous = snapshot_factory("20260710000001")
    payload = snapshot_factory("20260710000002").model_dump()
    payload["payment_date"] = None
    payload["field_presence"]["payment_date"] = False
    payload["sources"].pop("payment_date")
    payload["amount_krw"] = 9_500_000_000
    current = CBSubmissionSnapshot.model_validate(payload)
    ctx = corrected_context(previous, current)
    financial = financial_snapshot(
        assets_current=100_000_000_000,
        operating_cash_flow_current_cumulative=1,
        operating_cash_flow_prior_cumulative=1,
        liabilities_current=100,
        equity_current=100,
        liabilities_prior=100,
        equity_prior=100,
    )
    ctx = ctx.model_copy(
        update={
            "financial_snapshot": financial,
            "recent_events": [ctx.event],
            "recent_event_count": 1,
            "f1_history_complete": True,
        }
    )

    result = evaluate(ctx)

    assert all(
        item.evaluation_status is not EvaluationStatus.NOT_EVALUATED
        for item in result.signals
    )
    assert signal(result, "F5").evaluation_status is EvaluationStatus.TRIGGERED
    assert result.data_quality is DataQuality.PARTIAL


def test_purpose_sum_mismatch_makes_nonmaterial_correction_not_evaluated() -> None:
    previous = snapshot_factory("20260710000001")
    previous = previous.model_copy(
        update={"use_of_proceeds": previous.use_of_proceeds.model_copy(update={"operating_krw": 100})}
    )
    current = snapshot_factory("20260710000002").model_copy(
        update={
            "use_of_proceeds": previous.use_of_proceeds.model_copy(update={"operating_krw": 200}),
            "warning_codes": [WarningCode.PURPOSE_SUM_MISMATCH],
        }
    )

    result = evaluate(corrected_context(previous, current))

    assert signal(result, "F5").evaluation_status is EvaluationStatus.NOT_EVALUATED
    assert result.data_quality is DataQuality.PARTIAL


def test_document_extraction_unavailable_blocks_an_otherwise_negative_f5() -> None:
    previous = snapshot_factory("20260710000001")
    current = snapshot_factory("20260710000002")
    ctx = corrected_context(previous, current).model_copy(
        update={"warning_codes": [WarningCode.DOCUMENT_EXTRACTION_UNAVAILABLE]}
    )

    result = evaluate(ctx)

    assert signal(result, "F5").evaluation_status is EvaluationStatus.NOT_EVALUATED
    assert result.data_quality is DataQuality.PARTIAL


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


def test_result_preserves_explicit_pilot_scope_and_company_name() -> None:
    result = evaluate(context(scope=AnalysisScope.PILOT, corp_name="테스트 주식회사"))

    assert result.scope is AnalysisScope.PILOT
    assert result.corp_name == "테스트 주식회사"


def test_triggered_signal_with_missing_evidence_coverage_is_failed_and_nonpromotable() -> None:
    ctx = context(financial=financial_snapshot(assets_current=100_000_000_000))

    result = __import__("signaldart.signal_engine", fromlist=["evaluate_signals"]).evaluate_signals(
        ctx, EvidenceBuilder(run_id=ctx.run_id), signal_config()
    )

    assert signal(result, "F2").evaluation_status is EvaluationStatus.TRIGGERED
    assert WarningCode.EVIDENCE_COVERAGE_MISSING in result.warning_codes
    assert result.data_quality is DataQuality.FAILED
