from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import date
from decimal import Decimal

import pytest

from signaldart.evidence import (
    EvidenceBuilder,
    validate_portfolio_metric_evidence_coverage,
)
from signaldart.portfolio_analysis import (
    METRIC_CODES,
    PortfolioAggregationContext,
    ScopeMixError,
    aggregate_portfolio_findings,
    portfolio_metric_to_row,
)
from signaldart.schemas import (
    AnalysisResult,
    AnalysisScope,
    CBEvent,
    ChangeDimension,
    ConfidenceLevel,
    CorrectionKind,
    CorrectionChangeVector,
    DataQuality,
    DisclosureSummary,
    EvidenceDraft,
    EvaluationStatus,
    FieldChange,
    PortfolioAnalysis,
    PortfolioMetric,
    ReviewPriority,
    SignalEvaluation,
    SourceLocation,
    WarningCode,
)
from tests.factories import event_factory


EXPECTED_METRIC_CODES = (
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
)
SIGNAL_CODES = ("F1", "F2", "F3", "F4", "F5")


def aggregation_context(
    *,
    scope: AnalysisScope = AnalysisScope.WATCHLIST,
    run_id: str = "run-portfolio",
    company_count: int = 8,
    query_start_date: date = date(2026, 1, 1),
    query_end_date: date = date(2026, 12, 31),
) -> PortfolioAggregationContext:
    return PortfolioAggregationContext(
        run_id=run_id,
        scope=scope,
        company_count=company_count,
        query_start_date=query_start_date,
        query_end_date=query_end_date,
    )


def typed_submission_context(
    event: CBEvent,
    *,
    evidence_mutation: dict[str, object] | None = None,
    extra_evidence: bool = False,
) -> PortfolioAggregationContext:
    snapshot = event.snapshot_history[0]
    submission = DisclosureSummary(
        submission_id=snapshot.submission_id,
        corp_code=event.corp_code,
        corp_name="Example Corp",
        receipt_date=snapshot.receipt_date,
        raw_report_name="전환사채권발행결정",
        normalized_type="convertible_bond_issuance_decision",
        is_correction=False,
        correction_kind=CorrectionKind.NONE,
    )
    builder = EvidenceBuilder(
        run_id="run-portfolio",
        replay_stage="T2",
    )
    record = builder.add_source(
        EvidenceDraft(
            run_id=builder.run_id,
            corp_code=event.corp_code,
            event_id=event.event_id,
            submission_id=submission.submission_id,
            claim_code="PORTFOLIO_SUBMISSION",
            source_type="disclosure_registry",
            source_submission_id=submission.submission_id,
            field_or_account="submission_id",
            normalized_value=submission.submission_id,
        )
    )
    if evidence_mutation:
        record = record.model_copy(update=evidence_mutation)
    evidence = [record]
    if extra_evidence:
        evidence.append(
            record.model_copy(
                update={
                    "evidence_id": "EV-EXTRA",
                    "submission_id": None,
                }
            )
        )
    return PortfolioAggregationContext(
        run_id=builder.run_id,
        scope=AnalysisScope.WATCHLIST,
        company_count=1,
        query_start_date=date(2026, 1, 1),
        query_end_date=date(2026, 12, 31),
        submissions=(submission,),
        submission_evidence=tuple(evidence),
        company_corp_codes=(event.corp_code,),
        stage="T2",
    )


def portfolio_event(
    event_id: str,
    *,
    correction_count: int = 0,
    corp_code: str = "00126380",
    submission_prefix: str | None = None,
    receipt_date: date = date(2026, 7, 10),
) -> CBEvent:
    event = event_factory(
        correction_count=correction_count,
        event_id=event_id,
        receipt_date=receipt_date,
        submission_prefix=submission_prefix or f"{event_id}-",
    )
    if corp_code == event.corp_code:
        return event
    payload = event.model_dump()
    payload["corp_code"] = corp_code
    for snapshot in payload["snapshot_history"]:
        snapshot["corp_code"] = corp_code
    payload["latest_snapshot"] = payload["snapshot_history"][-1]
    return CBEvent.model_validate(payload)


def result_for(
    event: CBEvent,
    *,
    scope: AnalysisScope = AnalysisScope.WATCHLIST,
    triggered: tuple[str, ...] = (),
    statuses: dict[str, EvaluationStatus] | None = None,
    quality: DataQuality = DataQuality.COMPLETE,
    result_evidence_ids: list[str] | None = None,
) -> AnalysisResult:
    status_by_code = statuses or {}
    signals: list[SignalEvaluation] = []
    for code in SIGNAL_CODES:
        default = (
            EvaluationStatus.TRIGGERED
            if code in triggered
            else EvaluationStatus.NOT_APPLICABLE
            if code == "F5" and event.correction_count == 0
            else EvaluationStatus.NOT_TRIGGERED
        )
        status = status_by_code.get(code, default)
        signals.append(
            SignalEvaluation(
                code=code,
                evaluation_status=status,
                evidence_ids=(
                    [
                        f"EV-signal-{event.event_id}-{code}-b",
                        f"EV-signal-{event.event_id}-{code}-a",
                    ]
                    if status is EvaluationStatus.TRIGGERED
                    else []
                ),
            )
        )
    return AnalysisResult(
        event_id=event.event_id,
        scope=scope,
        corp_code=event.corp_code,
        corp_name=f"Company {event.corp_code}",
        latest_submission_id=event.latest_submission_id,
        filing_date=event.latest_snapshot.receipt_date,
        review_priority=ReviewPriority.INFO,
        data_quality=quality,
        signals=signals,
        correction_count=event.correction_count,
        evidence_ids=(
            result_evidence_ids
            if result_evidence_ids is not None
            else [
                f"EV-result-{event.event_id}-b",
                f"EV-result-{event.event_id}-a",
            ]
        ),
    )


def field_change(dimension: ChangeDimension, *, metadata_only: bool = False) -> FieldChange:
    if metadata_only:
        return FieldChange(
            dimension=ChangeDimension.COUNTERPARTY,
            field="counterparty_metadata.country",
            before="KR",
            after="US",
            direction="changed",
            material=False,
        )
    values = {
        ChangeDimension.AMOUNT: {
            "field": "amount_krw",
            "before": 100,
            "after": 200,
            "direction": "increase",
        },
        ChangeDimension.SCHEDULE: {
            "field": "payment_date",
            "before": date(2026, 7, 20),
            "after": date(2026, 8, 20),
            "direction": "delayed",
            "delta_days": 31,
        },
        ChangeDimension.PURPOSE: {
            "field": "use_of_proceeds.operating_krw",
            "before": 0,
            "after": 100,
            "direction": "increase",
        },
        ChangeDimension.MATURITY_AND_OPTIONS: {
            "field": "repayment_method",
            "before": "lump_sum",
            "after": "installments",
            "direction": "changed",
        },
        ChangeDimension.COUNTERPARTY: {
            "field": "counterparty_entity",
            "before": "Fund A",
            "after": "Fund B",
            "direction": "changed",
        },
        ChangeDimension.COLLATERAL: {
            "field": "collateral.exists",
            "before": False,
            "after": True,
            "direction": "changed",
        },
    }
    return FieldChange(
        dimension=dimension,
        material=True,
        **values[dimension],
    )


def vector_for(
    event: CBEvent,
    pair_index: int,
    *dimensions: ChangeDimension,
    metadata_only: bool = False,
) -> CorrectionChangeVector:
    evidence_ids = [
        f"EV-vector-{event.event_id}-{pair_index}-b",
        f"EV-vector-{event.event_id}-{pair_index}-a",
    ]
    changes = (
        [field_change(ChangeDimension.COUNTERPARTY, metadata_only=True)]
        if metadata_only
        else [field_change(dimension) for dimension in dimensions]
    )
    changes = [
        change.model_copy(update={"evidence_ids": evidence_ids})
        for change in changes
    ]
    return CorrectionChangeVector(
        event_id=event.event_id,
        from_submission_id=event.submission_ids[pair_index],
        to_submission_id=event.submission_ids[pair_index + 1],
        changes=changes,
        evidence_ids=sorted(evidence_ids),
    )


def metric(analysis: PortfolioAnalysis, code: str) -> PortfolioMetric:
    return next(item for item in analysis.metrics if item.metric_code == code)


def signal_evidence(result: AnalysisResult, code: str) -> set[str]:
    return set(next(item for item in result.signals if item.code == code).evidence_ids)


def unrelated_f3_evidence(event: CBEvent) -> tuple[EvidenceBuilder, str]:
    builder = EvidenceBuilder(run_id="run-portfolio")
    current = builder.add_source(
        EvidenceDraft(
            run_id=builder.run_id,
            corp_code=event.corp_code,
            event_id=event.event_id,
            submission_id=event.latest_submission_id,
            claim_code="F3_CURRENT",
            source_type="financial_api",
            source_submission_id=event.latest_submission_id,
            field_or_account="operating_cash_flow",
            normalized_value=-1,
        )
    )
    prior = builder.add_source(
        EvidenceDraft(
            run_id=builder.run_id,
            corp_code=event.corp_code,
            event_id=event.event_id,
            submission_id=event.latest_submission_id,
            claim_code="F3_PRIOR",
            source_type="financial_api",
            source_submission_id=event.latest_submission_id,
            field_or_account="operating_cash_flow",
            normalized_value=-1,
        )
    )
    calculation = builder.add_calculation(
        EvidenceDraft(
            run_id=builder.run_id,
            corp_code=event.corp_code,
            event_id=event.event_id,
            submission_id=event.latest_submission_id,
            claim_code="F3_RESULT",
            source_type="deterministic_rule",
            source_submission_id=event.latest_submission_id,
            field_or_account="operating_cash_flow",
            formula="current_ocf < 0 and prior_ocf < 0",
            result=True,
        ),
        (current.evidence_id, prior.evidence_id),
    )
    return builder, calculation.evidence_id


def test_aggregation_context_is_frozen_and_rejects_invented_defaults() -> None:
    context = aggregation_context()

    with pytest.raises(FrozenInstanceError):
        context.company_count = 7  # type: ignore[misc]
    with pytest.raises(ScopeMixError, match="run_id"):
        aggregation_context(run_id=" ")
    with pytest.raises(ScopeMixError, match="company_count"):
        aggregation_context(company_count=-1)
    with pytest.raises(ScopeMixError, match="query"):
        aggregation_context(
            query_start_date=date(2026, 7, 11),
            query_end_date=date(2026, 7, 10),
        )


def test_public_boundary_revalidates_a_mutated_context() -> None:
    context = aggregation_context()
    object.__setattr__(context, "company_count", -1)

    with pytest.raises(ScopeMixError, match="context"):
        aggregate_portfolio_findings((), (), (), context)


def test_typed_submission_evidence_rejects_unbound_extra_record() -> None:
    event = portfolio_event(
        "evt-submission-extra",
        submission_prefix="202607100000",
    )

    with pytest.raises(ScopeMixError, match="cover every"):
        aggregate_portfolio_findings(
            (event,),
            (result_for(event),),
            (),
            typed_submission_context(event, extra_evidence=True),
        )


@pytest.mark.parametrize(
    "mutation",
    [
        {"raw_value": "invented"},
        {"unit": "submission"},
        {"formula": "invented"},
        {"result": 1},
        {
            "source_location": SourceLocation(
                source_type="fixture",
                source_path="invented.json",
            )
        },
        {"confidence": ConfidenceLevel.HIGH},
    ],
)
def test_typed_submission_evidence_requires_exact_source_shape(
    mutation: dict[str, object],
) -> None:
    event = portfolio_event(
        "evt-submission-shape",
        submission_prefix="202607100001",
    )

    with pytest.raises(ScopeMixError, match="bound to its disclosure"):
        aggregate_portfolio_findings(
            (event,),
            (result_for(event),),
            (),
            typed_submission_context(
                event,
                evidence_mutation=mutation,
            ),
        )


def test_empty_scope_emits_all_metrics_zero_rows_and_explicit_limitations() -> None:
    context = aggregation_context()

    analysis = aggregate_portfolio_findings((), (), (), context)

    assert METRIC_CODES == EXPECTED_METRIC_CODES
    assert tuple(item.metric_code for item in analysis.metrics) == EXPECTED_METRIC_CODES
    assert analysis.company_count == 8
    assert analysis.query_start_date == date(2026, 1, 1)
    assert analysis.query_end_date == date(2026, 12, 31)
    assert all(item.count == 0 for item in analysis.metrics)
    overcount = metric(analysis, "submission_overcount_rate_pct")
    assert overcount.denominator == 0
    assert overcount.rate_pct is None
    assert all(item.event_ids == [] for item in analysis.metrics)
    assert all(item.evidence_ids == [] for item in analysis.metrics)
    limitations = " ".join(analysis.limitations)
    assert context.scope.value in limitations
    assert "2026-01-01" in limitations and "2026-12-31" in limitations
    assert "submission versions" in limitations.lower()
    assert "events" in limitations.lower()
    assert "market-wide" in limitations.lower()


def test_empty_scope_allows_zero_company_count() -> None:
    analysis = aggregate_portfolio_findings(
        (), (), (), aggregation_context(company_count=0)
    )

    assert analysis.company_count == 0
    assert all(item.count == 0 for item in analysis.metrics)


def test_company_count_cannot_be_smaller_than_observed_corporations() -> None:
    first = portfolio_event("evt-company-bound-a", corp_code="00126380")
    second = portfolio_event("evt-company-bound-b", corp_code="99999999")

    with pytest.raises(ScopeMixError, match="company_count"):
        aggregate_portfolio_findings(
            (first, second),
            (result_for(first), result_for(second)),
            (),
            aggregation_context(company_count=1),
        )


def test_three_submissions_are_one_event_with_decimal_overcount_rate() -> None:
    event = portfolio_event("evt-three", correction_count=2)
    result = result_for(event)
    vectors = (
        vector_for(event, 0, ChangeDimension.SCHEDULE),
        vector_for(event, 1, ChangeDimension.PURPOSE),
    )

    analysis = aggregate_portfolio_findings(
        (event,), (result,), vectors, aggregation_context()
    )

    assert analysis.submission_count == 3
    assert analysis.event_count == 1
    assert analysis.correction_submission_count == 2
    assert analysis.events_with_correction == 1
    overcount = metric(analysis, "submission_overcount_rate_pct")
    assert overcount.count == 2
    assert overcount.denominator == 3
    assert overcount.rate_pct == Decimal("66.6666666667")


def test_rate_quantization_uses_decimal_round_half_up_at_ten_places() -> None:
    events = (
        portfolio_event("evt-rate-a", correction_count=2),
        portfolio_event("evt-rate-b", correction_count=1),
        portfolio_event("evt-rate-c", correction_count=1),
    )
    results = tuple(result_for(event) for event in events)

    analysis = aggregate_portfolio_findings(
        events, results, (), aggregation_context()
    )

    overcount = metric(analysis, "submission_overcount_rate_pct")
    assert overcount.count == 4
    assert overcount.denominator == 7
    assert overcount.rate_pct == Decimal("57.1428571429")


def test_event_and_result_id_sets_must_match_exactly_and_be_unique() -> None:
    event_a = portfolio_event("evt-set-a")
    event_b = portfolio_event("evt-set-b")
    result_a = result_for(event_a)
    result_b = result_for(event_b)

    with pytest.raises(ScopeMixError, match="event_id set"):
        aggregate_portfolio_findings(
            (event_a,), (), (), aggregation_context()
        )
    with pytest.raises(ScopeMixError, match="event_id set"):
        aggregate_portfolio_findings(
            (event_a,), (result_a, result_b), (), aggregation_context()
        )
    with pytest.raises(ScopeMixError, match="duplicate result"):
        aggregate_portfolio_findings(
            (event_a,), (result_a, result_a), (), aggregation_context()
        )
    duplicate_event = event_b.model_copy(update={"event_id": event_a.event_id})
    with pytest.raises(ScopeMixError, match="duplicate event"):
        aggregate_portfolio_findings(
            (event_a, duplicate_event),
            (result_a,),
            (),
            aggregation_context(),
        )


@pytest.mark.parametrize(
    "updates",
    [
        {"scope": AnalysisScope.PILOT},
        {"corp_code": "99999999"},
        {"latest_submission_id": "future-submission"},
        {"filing_date": date(2026, 7, 11)},
        {"correction_count": 0},
    ],
)
def test_result_identity_must_match_its_event(updates: dict[str, object]) -> None:
    event = portfolio_event("evt-result-bind", correction_count=1)
    mismatched = result_for(event).model_copy(update=updates)

    with pytest.raises(ScopeMixError, match="result"):
        aggregate_portfolio_findings(
            (event,), (mismatched,), (), aggregation_context()
        )


@pytest.mark.parametrize("missing_code", ["F1", "F5"])
def test_each_result_requires_the_exact_f1_through_f5_set(
    missing_code: str,
) -> None:
    event = portfolio_event(f"evt-missing-{missing_code.lower()}")
    payload = result_for(event).model_dump()
    payload["signals"] = [
        signal
        for signal in payload["signals"]
        if signal["code"] != missing_code
    ]
    incomplete = AnalysisResult.model_validate(payload)

    with pytest.raises(ScopeMixError, match="F1.*F5"):
        aggregate_portfolio_findings(
            (event,), (incomplete,), (), aggregation_context()
        )


def test_event_submission_membership_must_be_disjoint() -> None:
    event_a = portfolio_event("evt-overlap-a", correction_count=1)
    event_b = portfolio_event("evt-overlap-b", correction_count=1)
    overlapping = event_b.model_copy(
        update={
            "submission_ids": [
                event_a.submission_ids[0],
                event_b.submission_ids[1],
            ]
        }
    )

    with pytest.raises(ScopeMixError, match="submission"):
        aggregate_portfolio_findings(
            (event_a, overlapping),
            (result_for(event_a), result_for(overlapping)),
            (),
            aggregation_context(),
        )


def test_public_boundary_revalidates_copied_event_history_before_counting() -> None:
    event = portfolio_event("evt-invalid-history", correction_count=2)
    invalid = event.model_copy(
        update={"submission_ids": [event.submission_ids[0]]}
    )

    with pytest.raises(ScopeMixError, match="event"):
        aggregate_portfolio_findings(
            (invalid,),
            (result_for(invalid),),
            (),
            aggregation_context(),
        )


def test_public_boundary_revalidates_copied_analysis_result() -> None:
    event = portfolio_event("evt-invalid-result")
    result = result_for(event)
    invalid = result.model_copy(
        update={"signals": [*result.signals, result.signals[0]]}
    )

    with pytest.raises(ScopeMixError, match="result"):
        aggregate_portfolio_findings(
            (event,), (invalid,), (), aggregation_context()
        )


def test_vectors_must_target_known_adjacent_unique_version_pairs() -> None:
    event = portfolio_event("evt-vector-bind", correction_count=2)
    result = result_for(event)
    valid = vector_for(event, 0, ChangeDimension.SCHEDULE)
    unknown = valid.model_copy(update={"event_id": "evt-unknown"})
    nonadjacent = CorrectionChangeVector(
        event_id=event.event_id,
        from_submission_id=event.submission_ids[0],
        to_submission_id=event.submission_ids[2],
        changes=[field_change(ChangeDimension.SCHEDULE)],
    )

    with pytest.raises(ScopeMixError, match="unknown event"):
        aggregate_portfolio_findings(
            (event,), (result,), (unknown,), aggregation_context()
        )
    with pytest.raises(ScopeMixError, match="adjacent"):
        aggregate_portfolio_findings(
            (event,), (result,), (nonadjacent,), aggregation_context()
        )
    with pytest.raises(ScopeMixError, match="duplicate vector"):
        aggregate_portfolio_findings(
            (event,), (result,), (valid, valid), aggregation_context()
        )


def test_vector_evidence_must_equal_its_change_evidence_union() -> None:
    event = portfolio_event("evt-vector-evidence", correction_count=1)
    valid = vector_for(event, 0, ChangeDimension.SCHEDULE)
    vector = valid.model_copy(
        update={
            "evidence_ids": [
                *valid.evidence_ids,
                "EV-unrelated-vector",
            ]
        }
    )

    with pytest.raises(ScopeMixError, match="vector.*evidence"):
        aggregate_portfolio_findings(
            (event,),
            (result_for(event),),
            (vector,),
            aggregation_context(),
        )


def test_one_multilabel_vector_counts_each_dimension_and_one_compound_event() -> None:
    event = portfolio_event("evt-multilabel", correction_count=1)
    vector = vector_for(
        event,
        0,
        ChangeDimension.SCHEDULE,
        ChangeDimension.PURPOSE,
    )

    analysis = aggregate_portfolio_findings(
        (event,), (result_for(event),), (vector,), aggregation_context()
    )

    assert metric(analysis, "dimension_count_schedule").count == 1
    assert metric(analysis, "dimension_count_purpose").count == 1
    assert metric(analysis, "compound_change_event_count").count == 1
    assert metric(analysis, "dimension_count_schedule").event_ids == [
        event.event_id
    ]
    assert metric(analysis, "dimension_count_purpose").event_ids == [
        event.event_id
    ]


def test_separate_single_dimension_vectors_do_not_form_a_compound_event() -> None:
    event = portfolio_event("evt-separate", correction_count=2)
    vectors = (
        vector_for(event, 0, ChangeDimension.SCHEDULE),
        vector_for(event, 1, ChangeDimension.PURPOSE),
    )

    analysis = aggregate_portfolio_findings(
        (event,), (result_for(event),), vectors, aggregation_context()
    )

    assert metric(analysis, "dimension_count_schedule").count == 1
    assert metric(analysis, "dimension_count_purpose").count == 1
    assert metric(analysis, "compound_change_event_count").count == 0


def test_dimensions_are_deduplicated_by_event_across_correction_versions() -> None:
    event = portfolio_event("evt-dedupe", correction_count=2)
    vectors = (
        vector_for(event, 0, ChangeDimension.SCHEDULE),
        vector_for(event, 1, ChangeDimension.SCHEDULE),
    )

    analysis = aggregate_portfolio_findings(
        (event,), (result_for(event),), vectors, aggregation_context()
    )

    schedule = metric(analysis, "dimension_count_schedule")
    assert schedule.count == 1
    assert schedule.event_ids == [event.event_id]


def test_counterparty_metadata_is_neither_a_dimension_nor_compound_change() -> None:
    event = portfolio_event("evt-metadata", correction_count=1)
    vector = vector_for(event, 0, metadata_only=True)

    analysis = aggregate_portfolio_findings(
        (event,), (result_for(event),), (vector,), aggregation_context()
    )

    assert vector.counterparty_metadata_changed is True
    assert vector.dimension_flags.counterparty is False
    assert metric(analysis, "dimension_count_counterparty").count == 0
    assert metric(analysis, "compound_change_event_count").count == 0


def test_signal_and_cross_dimension_counts_use_only_triggered_statuses() -> None:
    event_a = portfolio_event("evt-signals-a", correction_count=1)
    event_b = portfolio_event("evt-signals-b", correction_count=1)
    result_a = result_for(
        event_a,
        triggered=("F1", "F2", "F3", "F4", "F5"),
    )
    result_b = result_for(
        event_b,
        statuses={
            "F1": EvaluationStatus.NOT_EVALUATED,
            "F2": EvaluationStatus.NOT_TRIGGERED,
            "F3": EvaluationStatus.NOT_EVALUATED,
            "F4": EvaluationStatus.NOT_TRIGGERED,
            "F5": EvaluationStatus.NOT_TRIGGERED,
        },
    )

    analysis = aggregate_portfolio_findings(
        (event_b, event_a),
        (result_b, result_a),
        (),
        aggregation_context(),
    )

    for code in SIGNAL_CODES:
        assert metric(analysis, f"signal_count_{code}").count == 1
        assert metric(analysis, f"signal_count_{code}").event_ids == [
            event_a.event_id
        ]
    assert result_a.review_priority is ReviewPriority.INFO
    assert metric(analysis, "cross_dimension_priority_count").count == 1
    assert metric(
        analysis, "cross_dimension_priority_count"
    ).event_ids == [event_a.event_id]


def test_repeated_cb_company_count_deduplicates_companies_and_excludes_unknown_f1() -> None:
    event_a = portfolio_event("evt-company-a", corp_code="00126380")
    event_b = portfolio_event("evt-company-b", corp_code="00126380")
    event_c = portfolio_event("evt-company-c", corp_code="99999999")
    result_a = result_for(event_a, triggered=("F1",))
    result_b = result_for(event_b, triggered=("F1",))
    result_c = result_for(
        event_c,
        statuses={"F1": EvaluationStatus.NOT_EVALUATED},
    )

    analysis = aggregate_portfolio_findings(
        (event_c, event_b, event_a),
        (result_a, result_c, result_b),
        (),
        aggregation_context(),
    )

    repeated = metric(analysis, "repeated_cb_company_count")
    assert repeated.count == 1
    assert repeated.event_ids == [event_a.event_id, event_b.event_id]


def test_data_quality_metrics_partition_every_event_exactly_once() -> None:
    complete = portfolio_event("evt-quality-complete")
    partial = portfolio_event("evt-quality-partial")
    failed = portfolio_event("evt-quality-failed")

    analysis = aggregate_portfolio_findings(
        (failed, complete, partial),
        (
            result_for(partial, quality=DataQuality.PARTIAL),
            result_for(failed, quality=DataQuality.FAILED),
            result_for(complete, quality=DataQuality.COMPLETE),
        ),
        (),
        aggregation_context(),
    )

    assert metric(analysis, "data_complete_count").event_ids == [
        complete.event_id
    ]
    assert metric(analysis, "data_partial_count").event_ids == [
        partial.event_id
    ]
    assert metric(analysis, "data_failed_count").event_ids == [
        failed.event_id
    ]
    assert sum(
        metric(analysis, code).count
        for code in (
            "data_complete_count",
            "data_partial_count",
            "data_failed_count",
        )
    ) == analysis.event_count


def test_metric_evidence_is_relevant_sorted_and_never_fabricated() -> None:
    event = portfolio_event("evt-evidence", correction_count=1)
    result = result_for(event, triggered=("F3", "F5"))
    vector = vector_for(event, 0, ChangeDimension.SCHEDULE)
    analysis = aggregate_portfolio_findings(
        (event,), (result,), (vector,), aggregation_context()
    )
    result_ids = set(result.evidence_ids)
    input_ids = (
        result_ids
        | set(vector.evidence_ids)
        | {
            evidence_id
            for signal in result.signals
            for evidence_id in signal.evidence_ids
        }
    )

    assert set(metric(analysis, "submission_count").evidence_ids) == result_ids
    assert set(
        metric(analysis, "dimension_count_schedule").evidence_ids
    ) == set(vector.evidence_ids)
    assert set(metric(analysis, "signal_count_F5").evidence_ids) == signal_evidence(
        result, "F5"
    )
    assert set(
        metric(analysis, "cross_dimension_priority_count").evidence_ids
    ) == signal_evidence(result, "F3") | signal_evidence(result, "F5")
    assert set(metric(analysis, "data_complete_count").evidence_ids) == result_ids
    assert metric(analysis, "dimension_count_amount").evidence_ids == []
    for item in analysis.metrics:
        assert item.event_ids == sorted(set(item.event_ids))
        assert item.evidence_ids == sorted(set(item.evidence_ids))
        assert set(item.evidence_ids) <= input_ids


def test_dimension_and_compound_metrics_do_not_borrow_result_evidence() -> None:
    event = portfolio_event("evt-vector-no-evidence", correction_count=1)
    builder, unrelated_id = unrelated_f3_evidence(event)
    result = result_for(event, result_evidence_ids=[unrelated_id])
    with_evidence = vector_for(
        event,
        0,
        ChangeDimension.SCHEDULE,
        ChangeDimension.PURPOSE,
    )
    vector = with_evidence.model_copy(
        update={
            "changes": [
                change.model_copy(update={"evidence_ids": []})
                for change in with_evidence.changes
            ],
            "evidence_ids": [],
        }
    )

    analysis = aggregate_portfolio_findings(
        (event,), (result,), (vector,), aggregation_context()
    )

    for code in (
        "dimension_count_schedule",
        "dimension_count_purpose",
        "compound_change_event_count",
    ):
        item = metric(analysis, code)
        assert item.evidence_ids == []
        assert validate_portfolio_metric_evidence_coverage(
            item, list(builder.records)
        ) == [WarningCode.EVIDENCE_COVERAGE_MISSING]


def test_signal_and_cross_metrics_use_only_qualifying_signal_evidence() -> None:
    event = portfolio_event("evt-signal-evidence", correction_count=1)
    result = result_for(
        event,
        triggered=("F3", "F5"),
        result_evidence_ids=["EV-unrelated-result"],
    )

    analysis = aggregate_portfolio_findings(
        (event,), (result,), (), aggregation_context()
    )

    assert set(metric(analysis, "signal_count_F3").evidence_ids) == (
        signal_evidence(result, "F3")
    )
    assert set(metric(analysis, "signal_count_F5").evidence_ids) == (
        signal_evidence(result, "F5")
    )
    assert set(
        metric(analysis, "cross_dimension_priority_count").evidence_ids
    ) == signal_evidence(result, "F3") | signal_evidence(result, "F5")


def test_unrelated_result_evidence_cannot_cover_evidence_free_f5() -> None:
    event = portfolio_event("evt-f5-no-evidence", correction_count=1)
    builder, unrelated_id = unrelated_f3_evidence(event)
    payload = result_for(
        event,
        triggered=("F5",),
        result_evidence_ids=[unrelated_id],
    ).model_dump()
    for signal in payload["signals"]:
        if signal["code"] == "F5":
            signal["evidence_ids"] = []
    result = AnalysisResult.model_validate(payload)

    analysis = aggregate_portfolio_findings(
        (event,), (result,), (), aggregation_context()
    )
    f5 = metric(analysis, "signal_count_F5")

    assert f5.evidence_ids == []
    assert validate_portfolio_metric_evidence_coverage(
        f5, list(builder.records)
    ) == [WarningCode.EVIDENCE_COVERAGE_MISSING]


def test_shuffled_inputs_produce_identical_stable_analysis() -> None:
    event_a = portfolio_event("evt-shuffle-a", correction_count=1)
    event_b = portfolio_event("evt-shuffle-b", correction_count=2)
    event_c = portfolio_event("evt-shuffle-c")
    events = (event_a, event_b, event_c)
    results = (
        result_for(event_a, triggered=("F1",)),
        result_for(event_b, triggered=("F3", "F5"), quality=DataQuality.PARTIAL),
        result_for(event_c, quality=DataQuality.FAILED),
    )
    vectors = (
        vector_for(event_a, 0, ChangeDimension.AMOUNT),
        vector_for(event_b, 0, ChangeDimension.SCHEDULE),
        vector_for(event_b, 1, ChangeDimension.PURPOSE),
    )

    first = aggregate_portfolio_findings(
        events, results, vectors, aggregation_context()
    )
    second = aggregate_portfolio_findings(
        tuple(reversed(events)),
        (results[1], results[2], results[0]),
        tuple(reversed(vectors)),
        aggregation_context(),
    )

    assert first.model_dump(mode="json") == second.model_dump(mode="json")


def test_pilot_and_watchlist_calls_remain_separate_and_reject_mixed_results() -> None:
    watch_event = portfolio_event("evt-watch", correction_count=1)
    pilot_event = portfolio_event(
        "evt-pilot", correction_count=1, corp_code="99999999"
    )
    watch_result = result_for(
        watch_event, scope=AnalysisScope.WATCHLIST, triggered=("F5",)
    )
    pilot_result = result_for(
        pilot_event, scope=AnalysisScope.PILOT, triggered=("F5",)
    )
    watch = aggregate_portfolio_findings(
        (watch_event,),
        (watch_result,),
        (vector_for(watch_event, 0, ChangeDimension.SCHEDULE),),
        aggregation_context(scope=AnalysisScope.WATCHLIST),
    )
    pilot = aggregate_portfolio_findings(
        (pilot_event,),
        (pilot_result,),
        (vector_for(pilot_event, 0, ChangeDimension.PURPOSE),),
        aggregation_context(
            scope=AnalysisScope.PILOT,
            run_id="run-pilot",
        ),
    )

    watch_events = {
        event_id for item in watch.metrics for event_id in item.event_ids
    }
    pilot_events = {
        event_id for item in pilot.metrics for event_id in item.event_ids
    }
    watch_evidence = {
        evidence_id for item in watch.metrics for evidence_id in item.evidence_ids
    }
    pilot_evidence = {
        evidence_id for item in pilot.metrics for evidence_id in item.evidence_ids
    }
    assert watch.scope is AnalysisScope.WATCHLIST
    assert pilot.scope is AnalysisScope.PILOT
    assert watch_events.isdisjoint(pilot_events)
    assert watch_evidence.isdisjoint(pilot_evidence)

    with pytest.raises(ScopeMixError, match="result"):
        aggregate_portfolio_findings(
            (pilot_event,),
            (pilot_result,),
            (),
            aggregation_context(scope=AnalysisScope.WATCHLIST),
        )


def test_maturity_dimension_stays_canonical_until_output_row_aliasing() -> None:
    event = portfolio_event("evt-maturity", correction_count=1)
    vector = vector_for(
        event, 0, ChangeDimension.MATURITY_AND_OPTIONS
    )
    analysis = aggregate_portfolio_findings(
        (event,), (result_for(event),), (vector,), aggregation_context()
    )
    maturity = metric(analysis, "dimension_count_maturity_options")

    assert maturity.dimension is ChangeDimension.MATURITY_AND_OPTIONS
    assert maturity.model_dump(mode="json")["dimension"] == "maturity_and_options"
    assert portfolio_metric_to_row(maturity)["dimension"] == "maturity_options"
    assert (
        portfolio_metric_to_row(
            metric(analysis, "dimension_count_amount")
        )["dimension"]
        == "amount"
    )
    assert portfolio_metric_to_row(metric(analysis, "event_count"))["dimension"] is None
