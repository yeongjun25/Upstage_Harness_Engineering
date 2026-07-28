from __future__ import annotations

import csv
import io
from datetime import date
from decimal import Decimal

import pytest

from signaldart.output_contracts import (
    OutputValidationError,
)
from signaldart.evidence import build_source_evidence_builder
from signaldart.reporting import (
    ANALYSIS_HEADINGS,
    DISCLAIMER,
    ClaimLedger,
    generate_analysis_findings,
    generate_daily_review,
    render_evidence_csv,
    render_portfolio_csv,
    render_signals_csv,
    sort_daily_results,
)
from signaldart.signal_engine import evaluate_signals
from signaldart.schemas import (
    AnalysisContext,
    AnalysisScope,
    EvaluationStatus,
    PortfolioAnalysis,
    PortfolioMetric,
    ReviewPriority,
    SignalEvaluation,
)
from tests.factories import event_factory
from tests.test_signal_engine import financial_snapshot, signal_config
from tests.test_output_contracts import (
    EVENT_ID,
    RUN_ID,
    SUBMISSION_ID,
    canonicalize_evidence_record,
    eid,
    evidence_record,
    reporting_bundle_factory,
)


def markdown_h2(text: str) -> list[str]:
    return [line.removeprefix("## ").strip() for line in text.splitlines() if line.startswith("## ")]


def csv_rows(text: str) -> list[dict[str, str]]:
    return list(csv.DictReader(io.StringIO(text)))


def test_analysis_findings_has_exact_six_reasoning_headings_in_order() -> None:
    bundle = reporting_bundle_factory()

    text = generate_analysis_findings(
        bundle.portfolio_analyses,
        bundle.run_context,
    )

    assert tuple(markdown_h2(text)) == ANALYSIS_HEADINGS == (
        "분석 범위",
        "파일럿에서 발견한 규칙 누락 유형",
        "관심기업 실행 관찰",
        "해석",
        "시스템 반영",
        "한계",
    )


@pytest.mark.parametrize(
    ("scope", "absent_heading"),
    [
        (AnalysisScope.WATCHLIST, "파일럿에서 발견한 규칙 누락 유형"),
        (AnalysisScope.PILOT, "관심기업 실행 관찰"),
    ],
)
def test_single_scope_report_explicitly_marks_other_scope_absent(
    scope: AnalysisScope,
    absent_heading: str,
) -> None:
    bundle = reporting_bundle_factory(scope=scope)

    text = generate_analysis_findings(
        bundle.portfolio_analyses,
        bundle.run_context,
    )

    section = text.split(f"## {absent_heading}", 1)[1].split("\n## ", 1)[0]
    assert "이번 실행 범위 아님" in section
    assert bundle.portfolio_analyses[0].scope.value in text


def test_analysis_renders_every_required_metric_and_never_invents_missing_zero() -> None:
    bundle = reporting_bundle_factory()
    analysis = bundle.portfolio_analyses[0]
    metrics = list(analysis.metrics)
    missing = metrics[0].model_copy(
        update={"count": None, "denominator": None, "rate_pct": None}
    )
    metrics[0] = missing
    analysis = analysis.model_copy(
        update={
            "submission_count": None,
            "metrics": metrics,
        }
    )

    text = generate_analysis_findings([analysis], bundle.run_context)

    for metric in metrics:
        assert metric.metric_code in text
    submission_line = next(
        line for line in text.splitlines() if "`submission_count`" in line
    )
    assert "데이터 없음" in submission_line
    assert ": 0" not in submission_line


def test_two_scopes_remain_separate_and_keep_independent_denominators() -> None:
    bundle = reporting_bundle_factory()
    watchlist = bundle.portfolio_analyses[0]
    pilot_metric = PortfolioMetric(
        run_id=RUN_ID,
        scope=AnalysisScope.PILOT,
        metric_code="submission_overcount_rate_pct",
        count=3,
        denominator=4,
        rate_pct=Decimal("25.0"),
    )
    pilot = PortfolioAnalysis(
        run_id=RUN_ID,
        scope=AnalysisScope.PILOT,
        company_count=8,
        query_start_date=date(2025, 1, 1),
        query_end_date=date(2025, 12, 31),
        metrics=[pilot_metric],
        limitations=["탐색 표본이며 전체 시장으로 일반화하지 않습니다."],
    )

    text = generate_analysis_findings([pilot, watchlist], bundle.run_context)

    pilot_section = text.split("## 파일럿에서 발견한 규칙 누락 유형", 1)[1].split(
        "\n## 관심기업 실행 관찰", 1
    )[0]
    watchlist_section = text.split("## 관심기업 실행 관찰", 1)[1].split(
        "\n## 해석", 1
    )[0]
    assert "denominator=4" in pilot_section
    assert "rate_pct=25.0%" in pilot_section
    assert "denominator=2" in watchlist_section
    assert "rate_pct=50.0%" in watchlist_section


def test_daily_review_contains_exact_disclaimer_and_required_facts() -> None:
    bundle = reporting_bundle_factory()

    text = generate_daily_review(
        bundle.results,
        bundle.run_context,
        evidence=bundle.evidence,
        run_log=bundle.run_log,
        narratives=bundle.narratives,
    )

    assert DISCLAIMER in text
    assert DISCLAIMER.splitlines() == [
        "본 결과는 공개 공시자료를 사전에 정의한 규칙으로 정리한 검토 보조자료이며,",
        "투자·신용·법률 판단을 대신하지 않습니다. 원공시와 추가 자료를 확인한 뒤",
        "사람이 최종 판단해야 합니다.",
    ]
    for required in (
        RUN_ID,
        "2026-07-10T18:00:00+09:00",
        EVENT_ID,
        SUBMISSION_ID,
        "PRIORITY_REVIEW",
        "PARTIAL",
        "F1|F2|F5",
        "정정 전후 변경",
        "REQUIRED_ACCOUNT_NOT_FOUND",
    ):
        assert required in text


def _result_with(
    base,
    *,
    event_id: str,
    latest_submission_id: str,
    priority: ReviewPriority,
    triggered: tuple[str, ...],
):
    signals = []
    for signal in base.signals:
        status = (
            EvaluationStatus.TRIGGERED
            if signal.code in triggered
            else EvaluationStatus.NOT_APPLICABLE
            if signal.code == "F5"
            else EvaluationStatus.NOT_TRIGGERED
        )
        signals.append(
            SignalEvaluation(
                code=signal.code,
                evaluation_status=status,
                evidence_ids=signal.evidence_ids if status is EvaluationStatus.TRIGGERED else [],
            )
        )
    return base.model_copy(
        update={
            "event_id": event_id,
            "latest_submission_id": latest_submission_id,
            "review_priority": priority,
            "signals": signals,
        }
    )


def test_daily_event_sort_is_priority_then_signal_count_f5_and_latest_receipt() -> None:
    base = reporting_bundle_factory().results[0]
    results = [
        _result_with(
            base,
            event_id="event-review",
            latest_submission_id="20260710000009",
            priority=ReviewPriority.REVIEW,
            triggered=("F1", "F2", "F5"),
        ),
        _result_with(
            base,
            event_id="event-one",
            latest_submission_id="20260710000001",
            priority=ReviewPriority.PRIORITY_REVIEW,
            triggered=("F1",),
        ),
        _result_with(
            base,
            event_id="event-no-f5",
            latest_submission_id="20260710000008",
            priority=ReviewPriority.PRIORITY_REVIEW,
            triggered=("F1", "F2"),
        ),
        _result_with(
            base,
            event_id="event-f5-old",
            latest_submission_id="20260710000002",
            priority=ReviewPriority.PRIORITY_REVIEW,
            triggered=("F1", "F5"),
        ),
        _result_with(
            base,
            event_id="event-f5-new",
            latest_submission_id="20260710000003",
            priority=ReviewPriority.PRIORITY_REVIEW,
            triggered=("F1", "F5"),
        ),
    ]

    assert [result.event_id for result in sort_daily_results(results)] == [
        "event-f5-new",
        "event-f5-old",
        "event-no-f5",
        "event-one",
        "event-review",
    ]


def test_csv_renderers_preserve_aliases_sorted_lists_and_empty_nulls() -> None:
    bundle = reporting_bundle_factory()

    signal = csv_rows(render_signals_csv(bundle.results, RUN_ID))[0]
    assert signal["latest_rcept_no"] == SUBMISSION_ID
    assert signal["triggered_signals"] == "F1|F2|F5"
    assert signal["not_evaluated_signals"] == "F3"
    assert signal["warning_codes"] == "REQUIRED_ACCOUNT_NOT_FOUND"
    assert signal["debt_ratio_change_pp"] == ""
    assert signal["not_applicable_signals"] == ""

    evidence = {
        row["evidence_id"]: row
        for row in csv_rows(render_evidence_csv(bundle.evidence))
    }
    ratio_id = eid("EV-F2-RATIO")
    assert evidence[ratio_id]["source_rcept_no"] == SUBMISSION_ID
    assert evidence[ratio_id]["parent_evidence_ids"] == "|".join(
        sorted([eid("EV-AMOUNT"), eid("EV-ASSETS")])
    )
    assert evidence[ratio_id]["normalized_value"] == ""
    assert evidence[ratio_id]["result"] == "15.0"

    portfolio = csv_rows(render_portfolio_csv(bundle.portfolio_analyses))
    assert portfolio[0]["run_id"] == RUN_ID
    assert portfolio[0]["scope"] == AnalysisScope.WATCHLIST.value
    maturity = next(
        row
        for row in portfolio
        if row["metric_code"] == "dimension_count_maturity_options"
    )
    assert maturity["dimension"] == "maturity_options"


def test_portfolio_csv_uses_approved_metric_order_for_every_input_permutation() -> None:
    bundle = reporting_bundle_factory()
    analysis = bundle.portfolio_analyses[0]
    reversed_analysis = analysis.model_copy(
        update={"metrics": list(reversed(analysis.metrics))}
    )

    expected_codes = [
        "submission_count",
        "event_count",
        "correction_submission_count",
        "events_with_correction",
        "submission_overcount_rate_pct",
        "dimension_count_amount",
        "dimension_count_schedule",
        "dimension_count_purpose",
        "dimension_count_maturity_options",
        "dimension_count_counterparty",
        "dimension_count_collateral",
        "compound_change_event_count",
        "repeated_cb_company_count",
        "signal_count_F1",
        "signal_count_F2",
        "signal_count_F3",
        "signal_count_F4",
        "signal_count_F5",
        "cross_dimension_priority_count",
        "data_complete_count",
        "data_partial_count",
        "data_failed_count",
    ]
    original = render_portfolio_csv([analysis])
    permuted = render_portfolio_csv([reversed_analysis])

    assert original == permuted
    assert [row["metric_code"] for row in csv_rows(permuted)] == expected_codes


def test_claim_ledger_accepts_typed_sources_and_rejects_untraceable_number() -> None:
    bundle = reporting_bundle_factory()
    ledger = ClaimLedger(bundle.evidence)

    assert ledger.evidence_text(
        "확인된 비율은 15.0%입니다.",
        [eid("EV-F2-RATIO")],
    ) == "확인된 비율은 15.0%입니다."
    assert ledger.evidence_text(
        "동일한 비율은 15%입니다.",
        [eid("EV-F2-RATIO")],
    ) == "동일한 비율은 15%입니다."
    metric = next(
        item
        for item in bundle.portfolio_analyses[0].metrics
        if item.metric_code == "submission_overcount_rate_pct"
    )
    assert ledger.metric(metric, "rate_pct", suffix="%") == "50.0%"
    assert ledger.execution(bundle.run_context, "as_of_datetime") == (
        "2026-07-10T18:00:00+09:00"
    )
    assert ledger.static("F1") == "F1"
    with pytest.raises(OutputValidationError, match="static claim"):
        ledger.static("77.7%")
    ledger.validate()
    ledger.validate_document(
        "확인된 비율은 15.0%이고 집계 비율은 50.0%이며 "
        "동일한 비율은 15%이고 기준시각은 "
        "2026-07-10T18:00:00+09:00입니다."
    )

    with pytest.raises(OutputValidationError, match="77.7"):
        ledger.evidence_text(
            "근거 없는 비율은 77.7%입니다.",
            [eid("EV-F2-RATIO")],
        )
    with pytest.raises(OutputValidationError, match="77.7"):
        ledger.validate_document("새로 끼워 넣은 비율은 77.7%입니다.")


@pytest.mark.parametrize(
    "text",
    (
        "확인된 비율은 15.5%입니다.",
        "확인된 비율은 +15.50%입니다.",
        "확인된 비율은 1.55e1%입니다.",
        "확인된 비율은 １５．５％입니다.",
    ),
)
def test_claim_ledger_canonicalizes_complete_equivalent_numeric_tokens(
    text: str,
) -> None:
    parent = evidence_record(
        "EV-PARENT",
        claim_code="DECIMAL_SOURCE",
        normalized_value=Decimal("15.5"),
    )
    record = evidence_record(
        "EV-DECIMAL",
        claim_code="DECIMAL",
        result=Decimal("15.5"),
        parent_evidence_ids=["EV-PARENT"],
    )
    ledger = ClaimLedger([parent, record])

    assert ledger.evidence_text(text, [record.evidence_id]) == text
    ledger.validate_document(text)


def test_claim_ledger_treats_runner_id_as_one_identifier() -> None:
    run_id = "run-20260728T120405000000+0900-5e6382113005"
    context = reporting_bundle_factory().run_context.model_copy(
        update={"run_id": run_id}
    )
    ledger = ClaimLedger()

    assert ledger.execution(context, "run_id") == run_id
    ledger.validate()
    ledger.validate_document(f"실행 ID: {run_id}")

    with pytest.raises(OutputValidationError, match="unregistered dynamic"):
        ledger.validate_document(
            "실행 ID: run-20260728T120405000000+0900-6e6382113005"
        )


@pytest.mark.parametrize(
    "text",
    (
        "근거와 다른 비율은 .15%입니다.",
        "근거와 다른 비율은 15.999%입니다.",
        "근거와 다른 비율은 15e10%입니다.",
        "근거와 다른 비율은 0x0F%입니다.",
        "근거와 다른 비율은 １５．９９９％입니다.",
        "근거와 다른 비율은 15,00%입니다.",
    ),
)
def test_claim_ledger_never_partially_matches_or_ignores_digit_bearing_tokens(
    text: str,
) -> None:
    bundle = reporting_bundle_factory()
    ledger = ClaimLedger(bundle.evidence)

    with pytest.raises(OutputValidationError, match="dynamic value"):
        ledger.evidence_text(text, [eid("EV-F2-RATIO")])


def test_claim_ledger_validates_dates_after_nfkc_normalization() -> None:
    record = evidence_record(
        "EV-DATE",
        claim_code="DATE",
        normalized_value=date(2026, 7, 10),
    )
    ledger = ClaimLedger([record])
    text = "확인일은 ２０２６－０７－１０입니다."

    assert ledger.evidence_text(text, [record.evidence_id]) == text
    ledger.validate_document(text)

    with pytest.raises(OutputValidationError, match="dynamic value"):
        ledger.evidence_text("잘못된 날짜는 2026-99-99입니다.", [record.evidence_id])


def test_portfolio_text_registers_numeric_bearing_scope_value() -> None:
    bundle = reporting_bundle_factory()
    analysis = bundle.portfolio_analyses[0]
    ledger = ClaimLedger(bundle.evidence)
    text = (
        f"Scope={analysis.scope.value}; company_count={analysis.company_count}; "
        f"query bounds={analysis.query_start_date} through "
        f"{analysis.query_end_date}."
    )

    assert ledger.portfolio_text(text, analysis) == text
    ledger.validate_document(text)


def test_claim_ledger_resolves_nested_f5_calculation_values() -> None:
    parent = evidence_record(
        "EV-PARENT",
        claim_code="F5_BEFORE:payment_date",
        normalized_value=date(2026, 8, 1),
    )
    record = evidence_record(
        "EV-F5-DIFF",
        claim_code="F5_DIFF",
        result={"delta_days": 45, "material": True},
        parent_evidence_ids=["EV-PARENT"],
    )
    ledger = ClaimLedger([parent, record])

    assert ledger.evidence_text(
        "납입일이 45일 변경됐습니다.",
        [record.evidence_id],
    ) == "납입일이 45일 변경됐습니다."
    ledger.validate()


def test_daily_renderer_traces_real_signal_engine_calculation_roots_to_sources() -> None:
    current = event_factory(
        correction_count=0,
        event_id="evt-current",
        receipt_date=date(2026, 7, 10),
        submission_prefix="202607100000",
    )
    prior = event_factory(
        correction_count=0,
        event_id="evt-prior",
        receipt_date=date(2026, 6, 10),
        submission_prefix="202606100000",
    )
    financial = financial_snapshot(
        assets_current=100_000_000_000,
        liabilities_current=60_000_000_000,
        equity_current=40_000_000_000,
        liabilities_prior=40_000_000_000,
        equity_prior=40_000_000_000,
        operating_cash_flow_current_cumulative=-1,
        operating_cash_flow_prior_cumulative=-1,
    )
    context = AnalysisContext(
        run_id=RUN_ID,
        scope=AnalysisScope.WATCHLIST,
        corp_name="Example Corp",
        event=current,
        current_snapshot=current.latest_snapshot,
        financial_snapshot=financial,
        recent_events=[current, prior],
        recent_event_count=2,
        f1_history_complete=True,
    )
    builder = build_source_evidence_builder(context)
    result = evaluate_signals(context, builder, signal_config())
    bundle = reporting_bundle_factory()

    text = generate_daily_review(
        [result],
        bundle.run_context,
        evidence=list(builder.records),
        run_log=bundle.run_log.model_copy(
            update={"events_processed": 1}
        ),
    )

    assert "2026-07-10" in text
    assert "최근 CB 사건 수: 2" in text
    assert "정정 전후 변경: 최초 제출" in text

    real_evidence = [
        record.model_copy(update={"stage": bundle.run_context.stage})
        for record in builder.records
    ]
    real_evidence_ids = {
        record.evidence_id for record in real_evidence
    }
    assert set(result.evidence_ids).issubset(real_evidence_ids)


def test_daily_review_renders_f5_before_after_values_with_evidence_ids() -> None:
    bundle = reporting_bundle_factory()
    before = canonicalize_evidence_record(
        evidence_record(
            "EV-F5-BEFORE-DATE",
            claim_code="F5_BEFORE:payment_date",
            normalized_value=date(2026, 8, 1),
        ).model_copy(
            update={
                "submission_id": "20260701000001",
                "source_type": "document_ai",
                "source_submission_id": SUBMISSION_ID,
            }
        )
    )
    after = evidence_record(
        "EV-F5-AFTER-DATE",
        claim_code="F5_AFTER:payment_date",
        normalized_value=date(2026, 9, 15),
    )
    diff = canonicalize_evidence_record(
        evidence_record(
            "EV-F5-DIFF-DATE",
            claim_code="F5_DIFF",
            result={"delta_days": 45, "material": True},
            parent_evidence_ids=[before.evidence_id, after.evidence_id],
        ).model_copy(update={"field_or_account": "payment_date"})
    )

    text = generate_daily_review(
        bundle.results,
        bundle.run_context,
        evidence=[*bundle.evidence, before, after, diff],
        run_log=bundle.run_log,
    )

    assert "payment_date: 2026-08-01 → 2026-09-15" in text
    assert (
        "접수번호 20260701000001 → 20260710000002"
        in text
    )
    assert "|".join(
        sorted([before.evidence_id, after.evidence_id, diff.evidence_id])
    ) in text
