"""Scope-safe deterministic aggregation for SignalDART portfolio findings."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Iterable

from .schemas import (
    AnalysisResult,
    AnalysisScope,
    CBEvent,
    ChangeDimension,
    CorrectionChangeVector,
    DataQuality,
    DisclosureSummary,
    EvidenceRecord,
    EvaluationStatus,
    PortfolioAnalysis,
    PortfolioMetric,
    SignalEvaluation,
)


METRIC_CODES = (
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
_DIMENSION_METRICS = (
    ("dimension_count_amount", ChangeDimension.AMOUNT),
    ("dimension_count_schedule", ChangeDimension.SCHEDULE),
    ("dimension_count_purpose", ChangeDimension.PURPOSE),
    (
        "dimension_count_maturity_options",
        ChangeDimension.MATURITY_AND_OPTIONS,
    ),
    ("dimension_count_counterparty", ChangeDimension.COUNTERPARTY),
    ("dimension_count_collateral", ChangeDimension.COLLATERAL),
)
_SIGNAL_CODES = ("F1", "F2", "F3", "F4", "F5")
_FILING_SIGNAL_CODES = frozenset({"F1", "F2", "F5"})
_FINANCIAL_SIGNAL_CODES = frozenset({"F3", "F4"})
_QUALITY_METRICS = (
    ("data_complete_count", DataQuality.COMPLETE),
    ("data_partial_count", DataQuality.PARTIAL),
    ("data_failed_count", DataQuality.FAILED),
)
_RATE_QUANTUM = Decimal("0.0000000001")


class ScopeMixError(ValueError):
    """Inputs do not belong to one explicit aggregation scope."""


@dataclass(frozen=True, slots=True)
class PortfolioAggregationContext:
    run_id: str
    scope: AnalysisScope
    company_count: int
    query_start_date: date
    query_end_date: date
    submissions: tuple[DisclosureSummary, ...] | None = None
    submission_evidence: tuple[EvidenceRecord, ...] | None = None
    company_corp_codes: tuple[str, ...] | None = None
    stage: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.run_id, str) or not self.run_id.strip():
            raise ScopeMixError("run_id must be a nonblank string")
        if not isinstance(self.scope, AnalysisScope):
            raise ScopeMixError("scope must be an AnalysisScope")
        if (
            isinstance(self.company_count, bool)
            or not isinstance(self.company_count, int)
            or self.company_count < 0
        ):
            raise ScopeMixError("company_count must be a nonnegative integer")
        if (
            not isinstance(self.query_start_date, date)
            or not isinstance(self.query_end_date, date)
            or self.query_start_date > self.query_end_date
        ):
            raise ScopeMixError("query date bounds are invalid")
        if (self.submissions is None) != (
            self.submission_evidence is None
        ):
            raise ScopeMixError(
                "typed submissions and submission evidence "
                "must be provided together"
            )
        if self.submissions is not None and (
            self.company_corp_codes is None
            or not isinstance(self.stage, str)
            or not self.stage.strip()
            or self.stage != self.stage.strip()
        ):
            raise ScopeMixError(
                "typed submissions require an explicit company universe "
                "and nonblank stage"
            )
        if self.company_corp_codes is not None:
            if (
                not all(
                    isinstance(item, str)
                    and len(item) == 8
                    and item.isdigit()
                    for item in self.company_corp_codes
                )
                or len(self.company_corp_codes)
                != len(set(self.company_corp_codes))
                or len(self.company_corp_codes) != self.company_count
            ):
                raise ScopeMixError(
                    "company universe must contain exactly company_count "
                    "unique eight-digit corp codes"
                )
        if self.submissions is not None:
            if (
                not all(
                    isinstance(item, DisclosureSummary)
                    for item in self.submissions
                )
                or len(self.submissions)
                != len(
                    {
                        item.submission_id
                        for item in self.submissions
                    }
                )
            ):
                raise ScopeMixError(
                    "submissions must be typed records with unique IDs"
                )
            company_corp_codes = set(self.company_corp_codes or ())
            if any(
                item.corp_code not in company_corp_codes
                for item in self.submissions
            ):
                raise ScopeMixError(
                    "submissions must belong to the company universe"
                )
            assert self.submission_evidence is not None
            if (
                not all(
                    isinstance(item, EvidenceRecord)
                    for item in self.submission_evidence
                )
                or len(self.submission_evidence)
                != len(
                    {
                        item.evidence_id
                        for item in self.submission_evidence
                    }
                )
            ):
                raise ScopeMixError(
                    "submission evidence must contain unique typed records"
                )


@dataclass(frozen=True, slots=True)
class _ValidatedInputs:
    events: tuple[CBEvent, ...]
    results_by_event: dict[str, AnalysisResult]
    vectors_by_event: dict[str, tuple[CorrectionChangeVector, ...]]


def _revalidate_model(record: Any, model_type: type[Any], label: str) -> Any:
    if not isinstance(record, model_type):
        raise ScopeMixError(f"{label} has an invalid record type")
    try:
        return model_type.model_validate(record.model_dump(mode="python"))
    except (TypeError, ValueError) as error:
        raise ScopeMixError(f"{label} record is invalid: {error}") from error


def _revalidate_context(context: Any) -> PortfolioAggregationContext:
    if not isinstance(context, PortfolioAggregationContext):
        raise ScopeMixError(
            "an explicit PortfolioAggregationContext is required"
        )
    try:
        submissions = (
            tuple(
                _revalidate_model(
                    submission,
                    DisclosureSummary,
                    "submission",
                )
                for submission in context.submissions
            )
            if context.submissions is not None
            else None
        )
        submission_evidence = (
            tuple(
                _revalidate_model(
                    record,
                    EvidenceRecord,
                    "submission evidence",
                )
                for record in context.submission_evidence
            )
            if context.submission_evidence is not None
            else None
        )
        return PortfolioAggregationContext(
            run_id=context.run_id,
            scope=context.scope,
            company_count=context.company_count,
            query_start_date=context.query_start_date,
            query_end_date=context.query_end_date,
            submissions=submissions,
            submission_evidence=submission_evidence,
            company_corp_codes=context.company_corp_codes,
            stage=context.stage,
        )
    except (AttributeError, ScopeMixError, TypeError) as error:
        raise ScopeMixError("aggregation context is invalid") from error


def _validate_inputs(
    events: tuple[CBEvent, ...],
    results: tuple[AnalysisResult, ...],
    vectors: tuple[CorrectionChangeVector, ...],
    context: PortfolioAggregationContext,
) -> _ValidatedInputs:
    events = tuple(
        _revalidate_model(event, CBEvent, "event") for event in events
    )
    if len({event.corp_code for event in events}) > context.company_count:
        raise ScopeMixError(
            "company_count cannot be smaller than observed corporations"
        )
    if context.company_corp_codes is not None and any(
        event.corp_code not in context.company_corp_codes
        for event in events
    ):
        raise ScopeMixError(
            "event corporation is outside the company universe"
        )
    event_ids = [event.event_id for event in events]
    if len(event_ids) != len(set(event_ids)):
        raise ScopeMixError("duplicate event_id values are not allowed")
    events_by_id = {event.event_id: event for event in events}

    seen_submissions: set[str] = set()
    for event in events:
        if len(event.submission_ids) != len(set(event.submission_ids)):
            raise ScopeMixError(
                f"event {event.event_id} has duplicate submission membership"
            )
        overlap = seen_submissions.intersection(event.submission_ids)
        if overlap:
            raise ScopeMixError(
                "event submission membership must be disjoint: "
                + ", ".join(sorted(overlap))
            )
        seen_submissions.update(event.submission_ids)
        filing_date = event.latest_snapshot.receipt_date
        if not (
            context.query_start_date
            <= filing_date
            <= context.query_end_date
        ):
            raise ScopeMixError(
                f"event {event.event_id} filing_date is outside query bounds"
            )
    if context.submissions is not None:
        context_submissions = {
            submission.submission_id: submission
            for submission in context.submissions
        }
        if not seen_submissions.issubset(context_submissions):
            raise ScopeMixError(
                "selected event versions require typed disclosure records"
            )
        event_id_by_submission = {
            submission_id: event.event_id
            for event in events
            for submission_id in event.submission_ids
        }
        if any(
            submission.submission_id not in event_id_by_submission
            and not (
                context.query_start_date
                <= submission.receipt_date
                <= context.query_end_date
            )
            for submission in context.submissions
        ):
            raise ScopeMixError(
                "unmatched submissions must be inside query bounds"
            )
        for event in events:
            for snapshot in event.snapshot_history:
                submission = context_submissions.get(
                    snapshot.submission_id
                )
                if submission is None:
                    continue
                expected_correction = (
                    snapshot.submission_id
                    != event.original_submission_id
                )
                if (
                    submission.corp_code != event.corp_code
                    or submission.receipt_date != snapshot.receipt_date
                    or submission.is_correction != expected_correction
                ):
                    raise ScopeMixError(
                        "typed submission contradicts its event version"
                    )
        event_original_ids = {
            event.original_submission_id for event in events
        }
        if any(
            submission.submission_id in event_original_ids
            and submission.is_correction
            for submission in context.submissions
        ):
            raise ScopeMixError(
                "original event submission cannot be a correction"
            )
        event_correction_ids = {
            submission_id
            for event in events
            for submission_id in event.submission_ids[1:]
        }
        if any(
            submission.submission_id in event_correction_ids
            and not submission.is_correction
            for submission in context.submissions
        ):
            raise ScopeMixError(
                "correction event submission must be marked correction"
            )
        assert context.submission_evidence is not None
        evidence_by_submission: dict[str, list[EvidenceRecord]] = (
            defaultdict(list)
        )
        for record in context.submission_evidence:
            if record.submission_id is not None:
                evidence_by_submission[record.submission_id].append(
                    record
                )
        if (
            len(context.submission_evidence)
            != len(context_submissions)
            or set(evidence_by_submission) != set(context_submissions)
        ):
            raise ScopeMixError(
                "submission evidence must cover every typed submission exactly"
            )
        for submission_id, submission in context_submissions.items():
            records = evidence_by_submission[submission_id]
            expected_claim = (
                "PORTFOLIO_CORRECTION_SUBMISSION"
                if submission.is_correction
                else "PORTFOLIO_SUBMISSION"
            )
            if len(records) != 1:
                raise ScopeMixError(
                    "each typed submission requires one evidence record"
                )
            record = records[0]
            if (
                record.run_id != context.run_id
                or record.stage != context.stage
                or record.corp_code != submission.corp_code
                or record.event_id
                != event_id_by_submission.get(submission_id)
                or record.claim_code != expected_claim
                or record.evidence_phase != "source"
                or record.source_type != "disclosure_registry"
                or record.source_submission_id != submission_id
                or record.field_or_account != "submission_id"
                or record.raw_value is not None
                or record.normalized_value != submission_id
                or record.unit is not None
                or record.formula is not None
                or record.result is not None
                or record.source_location is not None
                or record.confidence is not None
                or record.parent_evidence_ids
            ):
                raise ScopeMixError(
                    "submission evidence is not bound to its disclosure"
                )

    results = tuple(
        _revalidate_model(result, AnalysisResult, "result")
        for result in results
    )
    result_ids = [result.event_id for result in results]
    if len(result_ids) != len(set(result_ids)):
        raise ScopeMixError("duplicate result event_id values are not allowed")
    if set(result_ids) != set(event_ids):
        raise ScopeMixError(
            "event/result event_id sets must match exactly"
        )
    results_by_event = {result.event_id: result for result in results}
    for event_id, event in events_by_id.items():
        result = results_by_event[event_id]
        signal_codes = [signal.code for signal in result.signals]
        if (
            len(signal_codes) != len(_SIGNAL_CODES)
            or set(signal_codes) != set(_SIGNAL_CODES)
        ):
            raise ScopeMixError(
                f"result {event_id} must contain exactly one F1 through F5 evaluation"
            )
        if (
            result.scope is not context.scope
            or result.corp_code != event.corp_code
            or result.latest_submission_id != event.latest_submission_id
            or result.filing_date != event.latest_snapshot.receipt_date
            or result.correction_count != event.correction_count
        ):
            raise ScopeMixError(
                f"result {event_id} does not match its event and scope"
            )

    vectors = tuple(
        _revalidate_model(vector, CorrectionChangeVector, "vector")
        for vector in vectors
    )
    seen_pairs: set[tuple[str, str, str]] = set()
    grouped: dict[str, list[CorrectionChangeVector]] = defaultdict(list)
    for vector in vectors:
        event = events_by_id.get(vector.event_id)
        if event is None:
            raise ScopeMixError(
                f"vector targets unknown event {vector.event_id}"
            )
        canonical_evidence_ids = sorted(
            {
                evidence_id
                for change in vector.changes
                for evidence_id in change.evidence_ids
            }
        )
        if vector.evidence_ids != canonical_evidence_ids:
            raise ScopeMixError(
                f"vector {vector.event_id} evidence must equal "
                "the change evidence union"
            )
        pair = (
            vector.event_id,
            vector.from_submission_id,
            vector.to_submission_id,
        )
        if pair in seen_pairs:
            raise ScopeMixError(
                "duplicate vector version pair: "
                f"{vector.event_id}/{vector.from_submission_id}/"
                f"{vector.to_submission_id}"
            )
        seen_pairs.add(pair)
        adjacent_pairs = set(
            zip(event.submission_ids, event.submission_ids[1:])
        )
        if (
            vector.from_submission_id,
            vector.to_submission_id,
        ) not in adjacent_pairs:
            raise ScopeMixError(
                f"vector {vector.event_id} must compare adjacent versions"
            )
        derived_dimensions = {
            change.dimension
            for change in vector.changes
            if not (
                change.dimension is ChangeDimension.COUNTERPARTY
                and (
                    change.field == "counterparty_metadata"
                    or change.field.startswith("counterparty_metadata.")
                )
            )
        }
        if (
            vector.dimension_flags.active_dimensions()
            != derived_dimensions
            or vector.changed_dimension_count != len(derived_dimensions)
        ):
            raise ScopeMixError(
                f"vector {vector.event_id} dimension flags are inconsistent"
            )
        grouped[vector.event_id].append(vector)

    return _ValidatedInputs(
        events=tuple(sorted(events, key=lambda item: item.event_id)),
        results_by_event=results_by_event,
        vectors_by_event={
            event_id: tuple(
                sorted(
                    grouped.get(event_id, []),
                    key=lambda item: (
                        item.from_submission_id,
                        item.to_submission_id,
                    ),
                )
            )
            for event_id in sorted(events_by_id)
        },
    )


def _triggered_signal(
    result: AnalysisResult, code: str
) -> SignalEvaluation | None:
    return next(
        (
            signal
            for signal in result.signals
            if signal.code == code
            and signal.evaluation_status is EvaluationStatus.TRIGGERED
        ),
        None,
    )


def _result_evidence(
    event_ids: Iterable[str],
    results_by_event: dict[str, AnalysisResult],
) -> set[str]:
    return {
        evidence_id
        for event_id in event_ids
        for evidence_id in results_by_event[event_id].evidence_ids
    }


def _signal_evidence(
    event_ids: Iterable[str],
    results_by_event: dict[str, AnalysisResult],
    signal_codes: Iterable[str],
) -> set[str]:
    event_ids = tuple(event_ids)
    evidence_ids: set[str] = set()
    for event_id in event_ids:
        result = results_by_event[event_id]
        for code in signal_codes:
            signal = _triggered_signal(result, code)
            if signal is not None:
                evidence_ids.update(signal.evidence_ids)
    return evidence_ids


def _metric(
    context: PortfolioAggregationContext,
    metric_code: str,
    count: int,
    event_ids: Iterable[str],
    evidence_ids: Iterable[str],
    *,
    dimension: ChangeDimension | None = None,
    denominator: int | None = None,
    rate_pct: Decimal | None = None,
    notes: str | None = None,
) -> PortfolioMetric:
    return PortfolioMetric(
        run_id=context.run_id,
        scope=context.scope,
        metric_code=metric_code,
        dimension=dimension,
        count=count,
        denominator=denominator,
        rate_pct=rate_pct,
        event_ids=sorted(set(event_ids)),
        evidence_ids=sorted(set(evidence_ids)),
        notes=notes,
    )


def _overcount_rate(count: int, denominator: int) -> Decimal | None:
    if denominator == 0:
        return None
    return (
        Decimal(count) / Decimal(denominator) * Decimal("100")
    ).quantize(_RATE_QUANTUM, rounding=ROUND_HALF_UP)


def _limitations(context: PortfolioAggregationContext) -> list[str]:
    return [
        (
            f"Scope={context.scope.value}; company_count="
            f"{context.company_count}; query bounds="
            f"{context.query_start_date.isoformat()} through "
            f"{context.query_end_date.isoformat()}."
        ),
        (
            "Submission versions and CB events are distinct analytical "
            "units; submission metrics are not event metrics."
        ),
        (
            "Findings apply only to the stated scope and query bounds; "
            "no market-wide inference is made."
        ),
    ]


def aggregate_portfolio_findings(
    events: Iterable[CBEvent],
    results: Iterable[AnalysisResult],
    vectors: Iterable[CorrectionChangeVector],
    context: PortfolioAggregationContext,
) -> PortfolioAnalysis:
    context = _revalidate_context(context)
    validated = _validate_inputs(
        tuple(events), tuple(results), tuple(vectors), context
    )
    events_by_id = {
        event.event_id: event for event in validated.events
    }
    results_by_event = validated.results_by_event
    all_event_ids = [event.event_id for event in validated.events]
    all_result_evidence = _result_evidence(
        all_event_ids, results_by_event
    )
    corrected_event_ids = [
        event.event_id
        for event in validated.events
        if event.correction_count > 0
    ]
    corrected_evidence = _result_evidence(
        corrected_event_ids, results_by_event
    )
    submission_evidence_ids = (
        {
            record.evidence_id
            for record in context.submission_evidence
        }
        if context.submission_evidence is not None
        else set()
    )
    correction_submission_evidence_ids = (
        {
            record.evidence_id
            for record in context.submission_evidence
            if record.claim_code
            == "PORTFOLIO_CORRECTION_SUBMISSION"
        }
        if context.submission_evidence is not None
        else set()
    )
    submission_count = (
        len(context.submissions)
        if context.submissions is not None
        else sum(len(event.submission_ids) for event in validated.events)
    )
    event_count = len(validated.events)
    correction_submission_count = (
        sum(
            submission.is_correction
            for submission in context.submissions
        )
        if context.submissions is not None
        else sum(event.correction_count for event in validated.events)
    )

    metrics: list[PortfolioMetric] = [
        _metric(
            context,
            "submission_count",
            submission_count,
            all_event_ids,
            all_result_evidence | submission_evidence_ids,
        ),
        _metric(
            context,
            "event_count",
            event_count,
            all_event_ids,
            all_result_evidence,
        ),
        _metric(
            context,
            "correction_submission_count",
            correction_submission_count,
            corrected_event_ids,
            corrected_evidence
            | correction_submission_evidence_ids,
        ),
        _metric(
            context,
            "events_with_correction",
            len(corrected_event_ids),
            corrected_event_ids,
            corrected_evidence,
        ),
        _metric(
            context,
            "submission_overcount_rate_pct",
            submission_count - event_count,
            all_event_ids,
            all_result_evidence | submission_evidence_ids,
            denominator=submission_count,
            rate_pct=_overcount_rate(
                submission_count - event_count, submission_count
            ),
            notes=(
                "Submission versions and deduplicated events use different "
                "counting units."
            ),
        ),
    ]

    for metric_code, dimension in _DIMENSION_METRICS:
        matching_vectors = [
            vector
            for event_id in all_event_ids
            for vector in validated.vectors_by_event[event_id]
            if getattr(vector.dimension_flags, dimension.value)
        ]
        event_ids = sorted(
            {vector.event_id for vector in matching_vectors}
        )
        evidence_ids: set[str] = set()
        evidence_ids.update(
            evidence_id
            for vector in matching_vectors
            for evidence_id in vector.evidence_ids
        )
        metrics.append(
            _metric(
                context,
                metric_code,
                len(event_ids),
                event_ids,
                evidence_ids,
                dimension=dimension,
            )
        )

    compound_vectors = [
        vector
        for event_id in all_event_ids
        for vector in validated.vectors_by_event[event_id]
        if vector.changed_dimension_count >= 2
    ]
    compound_event_ids = sorted(
        {vector.event_id for vector in compound_vectors}
    )
    compound_evidence: set[str] = set()
    compound_evidence.update(
        evidence_id
        for vector in compound_vectors
        for evidence_id in vector.evidence_ids
    )
    metrics.append(
        _metric(
            context,
            "compound_change_event_count",
            len(compound_event_ids),
            compound_event_ids,
            compound_evidence,
        )
    )

    f1_event_ids = [
        event_id
        for event_id in all_event_ids
        if _triggered_signal(results_by_event[event_id], "F1")
        is not None
    ]
    metrics.append(
        _metric(
            context,
            "repeated_cb_company_count",
            len(
                {
                    events_by_id[event_id].corp_code
                    for event_id in f1_event_ids
                }
            ),
            f1_event_ids,
            _signal_evidence(
                f1_event_ids, results_by_event, ("F1",)
            ),
        )
    )

    for code in _SIGNAL_CODES:
        event_ids = [
            event_id
            for event_id in all_event_ids
            if _triggered_signal(results_by_event[event_id], code)
            is not None
        ]
        metrics.append(
            _metric(
                context,
                f"signal_count_{code}",
                len(event_ids),
                event_ids,
                _signal_evidence(
                    event_ids, results_by_event, (code,)
                ),
            )
        )

    cross_event_ids: list[str] = []
    for event_id in all_event_ids:
        triggered_codes = {
            signal.code
            for signal in results_by_event[event_id].signals
            if signal.evaluation_status
            is EvaluationStatus.TRIGGERED
        }
        if (
            triggered_codes & _FILING_SIGNAL_CODES
            and triggered_codes & _FINANCIAL_SIGNAL_CODES
        ):
            cross_event_ids.append(event_id)
    metrics.append(
        _metric(
            context,
            "cross_dimension_priority_count",
            len(cross_event_ids),
            cross_event_ids,
            _signal_evidence(
                cross_event_ids,
                results_by_event,
                _SIGNAL_CODES,
            ),
        )
    )

    for metric_code, quality in _QUALITY_METRICS:
        event_ids = [
            event_id
            for event_id in all_event_ids
            if results_by_event[event_id].data_quality is quality
        ]
        metrics.append(
            _metric(
                context,
                metric_code,
                len(event_ids),
                event_ids,
                _result_evidence(event_ids, results_by_event),
            )
        )

    if tuple(metric.metric_code for metric in metrics) != METRIC_CODES:
        raise RuntimeError("portfolio metric construction order is invalid")
    return PortfolioAnalysis(
        run_id=context.run_id,
        scope=context.scope,
        company_count=context.company_count,
        query_start_date=context.query_start_date,
        query_end_date=context.query_end_date,
        submission_count=submission_count,
        event_count=event_count,
        correction_submission_count=correction_submission_count,
        events_with_correction=len(corrected_event_ids),
        compound_change_event_count=len(compound_event_ids),
        metrics=metrics,
        limitations=_limitations(context),
    )


def portfolio_metric_to_row(metric: PortfolioMetric) -> dict[str, Any]:
    dimension = metric.dimension.value if metric.dimension else None
    if metric.dimension is ChangeDimension.MATURITY_AND_OPTIONS:
        dimension = "maturity_options"
    return {
        "run_id": metric.run_id,
        "scope": metric.scope.value,
        "metric_code": metric.metric_code,
        "dimension": dimension,
        "count": metric.count,
        "denominator": metric.denominator,
        "rate_pct": metric.rate_pct,
        "event_ids": sorted(set(metric.event_ids)),
        "evidence_ids": sorted(set(metric.evidence_ids)),
        "notes": metric.notes,
    }
