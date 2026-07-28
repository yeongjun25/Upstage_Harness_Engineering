from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from signaldart.evidence import make_evidence_id
from signaldart.output_contracts import (
    EVIDENCE_HEADERS,
    OUTPUT_FILENAMES,
    PORTFOLIO_HEADERS,
    SIGNAL_HEADERS,
    OutputManifest,
    OutputValidationError,
    csv_scalar,
    pipe_join,
    portfolio_submission_anchor_sha256,
    validate_reporting_bundle,
    validate_safe_run_id,
)
from signaldart.schemas import (
    AnalysisResult,
    AnalysisScope,
    ChangeDimension,
    ConfidenceLevel,
    CorrectionKind,
    DataQuality,
    DisclosureSummary,
    EvaluationStatus,
    EvidenceCanonicalKey,
    EvidenceRecord,
    OcfStatus,
    PortfolioAnalysis,
    PortfolioMetric,
    PortfolioSubmissionAnchor,
    ReportingBundle,
    ReviewPriority,
    RunContext,
    RunLog,
    RunStatus,
    SignalEvaluation,
    SourceLocation,
    WarningCode,
)


RUN_ID = "run-20260710-T2"
CASE_ID = "correction-demo"
STAGE = "T2"
EVENT_ID = "CB-00126380-20260710-1"
SUBMISSION_ID = "20260710000002"
ORIGINAL_SUBMISSION_ID = "20260701000001"
HISTORY_EVENT_ID = "CB-00126380-20260620-1"
HISTORY_SUBMISSION_ID = "20260620000003"
UNMATCHED_SUBMISSION_ID = "20260709000004"

REQUIRED_METRIC_CODES = (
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

_EVIDENCE_ALIASES: dict[str, str] = {}


def eid(evidence_id: str) -> str:
    return _EVIDENCE_ALIASES.get(evidence_id, evidence_id)


def evidence_record(
    evidence_id: str,
    *,
    claim_code: str,
    normalized_value: object = None,
    result: object = None,
    parent_evidence_ids: list[str] | None = None,
    run_id: str = RUN_ID,
    stage: str = STAGE,
) -> EvidenceRecord:
    phase = "calculation" if parent_evidence_ids else "source"
    return canonicalize_evidence_record(EvidenceRecord(
        evidence_id=evidence_id,
        run_id=run_id,
        corp_code="00126380",
        event_id=EVENT_ID,
        submission_id=SUBMISSION_ID,
        claim_code=claim_code,
        stage=stage,
        evidence_phase=phase,
        source_type="cb_snapshot" if phase == "source" else "calculation",
        source_submission_id=SUBMISSION_ID,
        field_or_account=claim_code.lower(),
        raw_value=normalized_value,
        normalized_value=normalized_value,
        formula="source values" if phase == "calculation" else None,
        result=result,
        source_location=SourceLocation(
            source_type="fixture",
            source_submission_id=SUBMISSION_ID,
            source_path="fixtures/correction-demo.json",
        ),
        confidence=ConfidenceLevel.HIGH,
        parent_evidence_ids=parent_evidence_ids or [],
    ))


def portfolio_submission_evidence(
    evidence_id: str,
    submission_id: str,
    *,
    correction: bool,
    event_id: str | None = EVENT_ID,
    corp_code: str = "00126380",
) -> EvidenceRecord:
    return canonicalize_evidence_record(EvidenceRecord(
        evidence_id=evidence_id,
        run_id=RUN_ID,
        corp_code=corp_code,
        event_id=event_id,
        submission_id=submission_id,
        claim_code=(
            "PORTFOLIO_CORRECTION_SUBMISSION"
            if correction
            else "PORTFOLIO_SUBMISSION"
        ),
        stage=STAGE,
        evidence_phase="source",
        source_type="disclosure_registry",
        source_submission_id=submission_id,
        field_or_account="submission_id",
        normalized_value=submission_id,
    ))


def canonical_evidence_id(record: EvidenceRecord) -> str:
    return make_evidence_id(
        EvidenceCanonicalKey(
            claim_code=record.claim_code,
            event_id=record.event_id,
            submission_id=record.submission_id,
            source_type=record.source_type,
            source_submission_id=record.source_submission_id,
            field_or_account=record.field_or_account,
            normalized_value=record.normalized_value,
            unit=record.unit,
            formula=record.formula,
            result=record.result,
        )
    )


def canonicalize_evidence_record(record: EvidenceRecord) -> EvidenceRecord:
    canonical_id = canonical_evidence_id(record)
    _EVIDENCE_ALIASES[record.evidence_id] = canonical_id
    _EVIDENCE_ALIASES[canonical_id] = canonical_id
    return record.model_copy(
        update={
            "evidence_id": canonical_id,
            "parent_evidence_ids": [
                eid(parent_id) for parent_id in record.parent_evidence_ids
            ],
        }
    )


def canonicalize_bundle_evidence(bundle: ReportingBundle) -> ReportingBundle:
    canonical_by_current_id = {
        record.evidence_id: canonical_evidence_id(record)
        for record in bundle.evidence
    }
    evidence_id_map = {
        alias: canonical_by_current_id.get(current_id, current_id)
        for alias, current_id in _EVIDENCE_ALIASES.items()
    }
    evidence_id_map.update(canonical_by_current_id)
    _EVIDENCE_ALIASES.update(evidence_id_map)

    def resolve(evidence_id: str) -> str:
        return evidence_id_map.get(evidence_id, evidence_id)

    evidence = [
        record.model_copy(
            update={
                "evidence_id": evidence_id_map[record.evidence_id],
                "parent_evidence_ids": [
                    resolve(parent_id)
                    for parent_id in record.parent_evidence_ids
                ],
            }
        )
        for record in bundle.evidence
    ]
    results = [
        result.model_copy(
            update={
                "evidence_ids": [
                    resolve(evidence_id)
                    for evidence_id in result.evidence_ids
                ],
                "signals": [
                    signal.model_copy(
                        update={
                            "evidence_ids": [
                                resolve(evidence_id)
                                for evidence_id in signal.evidence_ids
                            ]
                        }
                    )
                    for signal in result.signals
                ],
            }
        )
        for result in bundle.results
    ]
    portfolio_analyses = [
        analysis.model_copy(
            update={
                "metrics": [
                    metric.model_copy(
                        update={
                            "evidence_ids": [
                                resolve(evidence_id)
                                for evidence_id in metric.evidence_ids
                            ]
                        }
                    )
                    for metric in analysis.metrics
                ]
            }
        )
        for analysis in bundle.portfolio_analyses
    ]
    narratives = [
        narrative.model_copy(
            update={
                "response": narrative.response.model_copy(
                    update={
                        "evidence_ids": [
                            resolve(evidence_id)
                            for evidence_id in narrative.response.evidence_ids
                        ]
                    }
                )
            }
        )
        for narrative in bundle.narratives
    ]
    return bundle.model_copy(
        update={
            "evidence": evidence,
            "results": results,
            "portfolio_analyses": portfolio_analyses,
            "narratives": narratives,
        }
    )


def replace_evidence_id(
    bundle: ReportingBundle,
    old_evidence_id: str,
    new_evidence_id: str,
) -> ReportingBundle:
    def rewrite(evidence_ids: list[str]) -> list[str]:
        return [
            new_evidence_id if value == old_evidence_id else value
            for value in evidence_ids
        ]

    return bundle.model_copy(
        update={
            "evidence": [
                record.model_copy(
                    update={
                        "evidence_id": (
                            new_evidence_id
                            if record.evidence_id == old_evidence_id
                            else record.evidence_id
                        ),
                        "parent_evidence_ids": rewrite(
                            record.parent_evidence_ids
                        ),
                    }
                )
                for record in bundle.evidence
            ],
            "results": [
                result.model_copy(
                    update={
                        "evidence_ids": rewrite(result.evidence_ids),
                        "signals": [
                            signal.model_copy(
                                update={
                                    "evidence_ids": rewrite(
                                        signal.evidence_ids
                                    )
                                }
                            )
                            for signal in result.signals
                        ],
                    }
                )
                for result in bundle.results
            ],
            "portfolio_analyses": [
                analysis.model_copy(
                    update={
                        "metrics": [
                            metric.model_copy(
                                update={
                                    "evidence_ids": rewrite(
                                        metric.evidence_ids
                                    )
                                }
                            )
                            for metric in analysis.metrics
                        ]
                    }
                )
                for analysis in bundle.portfolio_analyses
            ],
            "narratives": [
                narrative.model_copy(
                    update={
                        "response": narrative.response.model_copy(
                            update={
                                "evidence_ids": rewrite(
                                    narrative.response.evidence_ids
                                )
                            }
                        )
                    }
                )
                for narrative in bundle.narratives
            ],
        }
    )


def f1_window_evidence() -> EvidenceRecord:
    return canonicalize_evidence_record(EvidenceRecord(
        evidence_id="EV-F1-WINDOW",
        run_id=RUN_ID,
        corp_code="00126380",
        event_id=EVENT_ID,
        submission_id=SUBMISSION_ID,
        claim_code="F1_WINDOW",
        stage=STAGE,
        evidence_phase="source",
        source_type="monitoring_config",
        source_submission_id=SUBMISSION_ID,
        field_or_account="recent_event_lookback_days",
        normalized_value=365,
        unit="days",
    ))


def f1_event_evidence(
    evidence_id: str,
    *,
    event_id: str,
    submission_id: str,
    original_receipt_date: date,
) -> EvidenceRecord:
    return canonicalize_evidence_record(EvidenceRecord(
        evidence_id=evidence_id,
        run_id=RUN_ID,
        corp_code="00126380",
        event_id=event_id,
        submission_id=submission_id,
        claim_code="F1_EVENT",
        stage=STAGE,
        evidence_phase="source",
        source_type="event_registry",
        source_submission_id=submission_id,
        field_or_account="original_receipt_date",
        normalized_value=original_receipt_date,
        unit="date",
    ))


def f1_count_evidence() -> EvidenceRecord:
    return canonicalize_evidence_record(EvidenceRecord(
        evidence_id="EV-F1-COUNT",
        run_id=RUN_ID,
        corp_code="00126380",
        event_id=EVENT_ID,
        submission_id=SUBMISSION_ID,
        claim_code="F1_COUNT",
        stage=STAGE,
        evidence_phase="calculation",
        source_type="deterministic_rule",
        source_submission_id=SUBMISSION_ID,
        field_or_account="recent_event_count",
        formula="count(distinct original event_id)",
        result=2,
        parent_evidence_ids=[
            "EV-F1-CURRENT",
            "EV-F1-HISTORY",
            "EV-F1-WINDOW",
        ],
    ))


def reporting_bundle_factory(
    *,
    extra_sentence: str | None = None,
    scope: AnalysisScope = AnalysisScope.WATCHLIST,
) -> ReportingBundle:
    _EVIDENCE_ALIASES.clear()
    disclosures = [
        DisclosureSummary(
            submission_id=ORIGINAL_SUBMISSION_ID,
            corp_code="00126380",
            corp_name="삼성전자",
            receipt_date=date(2026, 7, 1),
            raw_report_name="전환사채권발행결정",
            normalized_type="convertible_bond_issuance_decision",
            is_correction=False,
            correction_kind=CorrectionKind.NONE,
        ),
        DisclosureSummary(
            submission_id=SUBMISSION_ID,
            corp_code="00126380",
            corp_name="삼성전자",
            receipt_date=date(2026, 7, 10),
            raw_report_name="[기재정정]전환사채권발행결정",
            normalized_type="convertible_bond_issuance_decision",
            is_correction=True,
            correction_kind=CorrectionKind.CONTENT,
        ),
    ]
    submissions = [
        PortfolioSubmissionAnchor(
            scope=scope,
            disclosure=disclosure,
            event_id=EVENT_ID,
            is_new=disclosure.submission_id == SUBMISSION_ID,
        )
        for disclosure in disclosures
    ]
    evidence = [
        evidence_record(
            "EV-EVENT",
            claim_code="EVENT_ID",
            normalized_value=EVENT_ID,
        ),
        evidence_record(
            "EV-SUBMISSION",
            claim_code="LATEST_SUBMISSION",
            normalized_value=SUBMISSION_ID,
        ),
        f1_window_evidence(),
        f1_event_evidence(
            "EV-F1-CURRENT",
            event_id=EVENT_ID,
            submission_id=ORIGINAL_SUBMISSION_ID,
            original_receipt_date=date(2026, 7, 1),
        ),
        f1_event_evidence(
            "EV-F1-HISTORY",
            event_id=HISTORY_EVENT_ID,
            submission_id=HISTORY_SUBMISSION_ID,
            original_receipt_date=date(2026, 6, 20),
        ),
        evidence_record(
            "EV-FILING-DATE",
            claim_code="FILING_DATE",
            normalized_value=date(2026, 7, 10),
        ),
        evidence_record(
            "EV-AMOUNT",
            claim_code="F2_NUMERATOR",
            normalized_value=15_000_000_000,
        ),
        evidence_record(
            "EV-ASSETS",
            claim_code="F2_DENOMINATOR",
            normalized_value=100_000_000_000,
        ),
        evidence_record(
            "EV-F2-RATIO",
            claim_code="F2_RATIO",
            result=Decimal("15.0"),
            parent_evidence_ids=["EV-AMOUNT", "EV-ASSETS"],
        ),
        f1_count_evidence(),
        evidence_record(
            "EV-CORRECTION-COUNT",
            claim_code="CORRECTION_COUNT",
            result=1,
            parent_evidence_ids=["EV-SUBMISSION"],
        ),
        evidence_record(
            "EV-F5",
            claim_code="F5_IMPORTANT_CORRECTION",
            result=True,
            parent_evidence_ids=["EV-SUBMISSION"],
        ),
        portfolio_submission_evidence(
            "EV-PORTFOLIO-ORIGINAL",
            ORIGINAL_SUBMISSION_ID,
            correction=False,
        ),
        portfolio_submission_evidence(
            "EV-PORTFOLIO-CORRECTION",
            SUBMISSION_ID,
            correction=True,
        ),
    ]
    signals = [
        SignalEvaluation(
            code="F1",
            evaluation_status=EvaluationStatus.TRIGGERED,
            value=2,
            threshold=2,
            formula="count(distinct original event_id)",
            evidence_ids=["EV-F1-COUNT"],
        ),
        SignalEvaluation(
            code="F2",
            evaluation_status=EvaluationStatus.TRIGGERED,
            value=Decimal("15.0"),
            evidence_ids=["EV-F2-RATIO"],
        ),
        SignalEvaluation(
            code="F3",
            evaluation_status=EvaluationStatus.NOT_EVALUATED,
        ),
        SignalEvaluation(
            code="F4",
            evaluation_status=EvaluationStatus.NOT_TRIGGERED,
        ),
        SignalEvaluation(
            code="F5",
            evaluation_status=EvaluationStatus.TRIGGERED,
            evidence_ids=["EV-F5"],
        ),
    ]
    result = AnalysisResult(
        event_id=EVENT_ID,
        scope=scope,
        corp_code="00126380",
        corp_name="삼성전자",
        latest_submission_id=SUBMISSION_ID,
        filing_date=date(2026, 7, 10),
        review_priority=ReviewPriority.PRIORITY_REVIEW,
        data_quality=DataQuality.PARTIAL,
        signals=signals,
        warning_codes=[WarningCode.REQUIRED_ACCOUNT_NOT_FOUND],
        financing_amount_krw=15_000_000_000,
        financing_to_assets_pct=Decimal("15.0"),
        cb_events_365d=2,
        ocf_status=OcfStatus.NOT_EVALUATED,
        correction_count=1,
        evidence_ids=[
            "EV-EVENT",
            "EV-SUBMISSION",
            "EV-FILING-DATE",
            "EV-AMOUNT",
            "EV-F2-RATIO",
            "EV-F1-COUNT",
            "EV-CORRECTION-COUNT",
            "EV-F5",
        ],
    )
    metrics: list[PortfolioMetric] = []
    top_level_counts = {
        "submission_count": 2,
        "event_count": 1,
        "correction_submission_count": 1,
        "events_with_correction": 1,
        "compound_change_event_count": 1,
    }
    for index, code in enumerate(REQUIRED_METRIC_CODES):
        dimension = (
            ChangeDimension(code.removeprefix("dimension_count_").replace(
                "maturity_options",
                "maturity_and_options",
            ))
            if code.startswith("dimension_count_")
            else None
        )
        if code == "submission_count":
            metrics.append(
                PortfolioMetric(
                    run_id=RUN_ID,
                    scope=scope,
                    metric_code=code,
                    count=2,
                    event_ids=[EVENT_ID],
                    evidence_ids=[
                        "EV-PORTFOLIO-ORIGINAL",
                        "EV-PORTFOLIO-CORRECTION",
                    ],
                )
            )
        elif code == "event_count":
            metrics.append(
                PortfolioMetric(
                    run_id=RUN_ID,
                    scope=scope,
                    metric_code=code,
                    count=1,
                    event_ids=[EVENT_ID],
                    evidence_ids=["EV-SUBMISSION"],
                )
            )
        elif code == "correction_submission_count":
            metrics.append(
                PortfolioMetric(
                    run_id=RUN_ID,
                    scope=scope,
                    metric_code=code,
                    count=1,
                    event_ids=[EVENT_ID],
                    evidence_ids=["EV-PORTFOLIO-CORRECTION"],
                )
            )
        elif code == "events_with_correction":
            metrics.append(
                PortfolioMetric(
                    run_id=RUN_ID,
                    scope=scope,
                    metric_code=code,
                    count=1,
                    event_ids=[EVENT_ID],
                    evidence_ids=["EV-SUBMISSION"],
                )
            )
        elif code == "submission_overcount_rate_pct":
            metrics.append(
                PortfolioMetric(
                    run_id=RUN_ID,
                    scope=scope,
                    metric_code=code,
                    dimension=dimension,
                    count=1,
                    denominator=2,
                    rate_pct=Decimal("50.0"),
                    event_ids=[EVENT_ID],
                    evidence_ids=[
                        "EV-PORTFOLIO-ORIGINAL",
                        "EV-PORTFOLIO-CORRECTION",
                    ],
                )
            )
        else:
            metrics.append(
                PortfolioMetric(
                    run_id=RUN_ID,
                    scope=scope,
                    metric_code=code,
                    dimension=dimension,
                    count=top_level_counts.get(
                        code,
                        2
                        if code == "signal_count_F1"
                        else int(index % 2 == 0),
                    ),
                    denominator=1 if code.startswith("dimension_count_") else None,
                    event_ids=[EVENT_ID] if index % 2 == 0 else [],
                    evidence_ids=["EV-SUBMISSION"] if index % 2 == 0 else [],
                )
            )
    portfolio = PortfolioAnalysis(
        run_id=RUN_ID,
        scope=scope,
        company_count=8,
        query_start_date=date(2026, 1, 1),
        query_end_date=date(2026, 7, 10),
        submission_count=2,
        event_count=1,
        correction_submission_count=1,
        events_with_correction=1,
        compound_change_event_count=1,
        metrics=metrics,
        representative_event_ids=[EVENT_ID],
        limitations=["해당 기업과 조회기간에만 유효합니다."],
    )
    kst = timezone(timedelta(hours=9))
    run_context = RunContext(
        run_id=RUN_ID,
        as_of_datetime=datetime(2026, 7, 10, 18, 0, tzinfo=kst),
        case_id=CASE_ID,
        stage=STAGE,
        scope=scope,
        watchlist_count=8,
        new_submissions_found=1,
        new_submission_ids=[SUBMISSION_ID],
        submission_anchor_sha256_by_id={
            anchor.disclosure.submission_id:
            portfolio_submission_anchor_sha256(anchor)
            for anchor in submissions
        },
    )
    run_log = RunLog(
        run_id=RUN_ID,
        mode="replay",
        case_id=CASE_ID,
        stage=STAGE,
        started_at=datetime(2026, 7, 10, 17, 59, tzinfo=kst),
        finished_at=datetime(2026, 7, 10, 18, 0, tzinfo=kst),
        run_status=RunStatus.PARTIAL_SUCCESS,
        watchlist_count=8,
        new_submissions_found=1,
        events_processed=1,
        duplicate_submissions_skipped=0,
        companies_succeeded=7,
        companies_partial=1,
        companies_failed=0,
        document_ai_fallback_count=1,
        llm_fallback_count=0,
        portfolio_metrics_generated=True,
        analysis_findings_generated=True,
        warnings=[WarningCode.REQUIRED_ACCOUNT_NOT_FOUND],
    )
    narratives = []
    if extra_sentence is not None:
        from signaldart.schemas import NarrativeResult, SolarResponse

        run_log = run_log.model_copy(update={"llm_fallback_count": 1})
        narratives = [
            NarrativeResult(
                response=SolarResponse(
                    headline="검토 보조 설명",
                    what_changed=[extra_sentence],
                    why_review=[],
                    next_checks=[],
                    limitations=[],
                    evidence_ids=["EV-F2-RATIO"],
                ),
                rendered_text=extra_sentence,
                source="deterministic_template",
                fallback_used=True,
                llm_fallback_count_increment=1,
            )
        ]
    return canonicalize_bundle_evidence(ReportingBundle(
        run_context=run_context,
        submissions=submissions,
        results=[result],
        portfolio_analyses=[portfolio],
        evidence=evidence,
        narratives=narratives,
        run_log=run_log,
    ))


def replace_evidence(
    bundle: ReportingBundle,
    evidence_id: str,
    **updates: object,
) -> ReportingBundle:
    evidence_id = eid(evidence_id)
    rewritten = bundle.model_copy(
        update={
            "evidence": [
                record.model_copy(update=updates)
                if record.evidence_id == evidence_id
                else record
                for record in bundle.evidence
            ]
        }
    )
    return canonicalize_bundle_evidence(rewritten)


def rewrite_correction_metrics(
    bundle: ReportingBundle,
    *,
    correction_count: int,
    correction_event_ids: list[str],
    correction_evidence_ids: list[str],
    events_with_correction: int,
) -> ReportingBundle:
    correction_evidence_ids = [
        eid(evidence_id) for evidence_id in correction_evidence_ids
    ]
    analysis = bundle.portfolio_analyses[0]
    metrics = []
    for metric in analysis.metrics:
        if metric.metric_code == "correction_submission_count":
            metric = metric.model_copy(
                update={
                    "count": correction_count,
                    "event_ids": correction_event_ids,
                    "evidence_ids": correction_evidence_ids,
                }
            )
        elif metric.metric_code == "events_with_correction":
            metric = metric.model_copy(
                update={
                    "count": events_with_correction,
                    "event_ids": correction_event_ids,
                    "evidence_ids": [],
                }
            )
        metrics.append(metric)
    rewritten = analysis.model_copy(
        update={
            "correction_submission_count": correction_count,
            "events_with_correction": events_with_correction,
            "metrics": metrics,
        }
    )
    return bundle.model_copy(
        update={"portfolio_analyses": [rewritten]}
    )


def eventless_correction_bundle() -> ReportingBundle:
    bundle = reporting_bundle_factory()
    unmatched_submission = DisclosureSummary(
        submission_id=UNMATCHED_SUBMISSION_ID,
        corp_code="00126380",
        corp_name="삼성전자",
        receipt_date=date(2026, 7, 9),
        raw_report_name="[기재정정]전환사채권발행결정",
        normalized_type="convertible_bond_issuance_decision",
        is_correction=True,
        correction_kind=CorrectionKind.CONTENT,
    )
    unmatched_evidence = portfolio_submission_evidence(
        "EV-PORTFOLIO-UNMATCHED",
        UNMATCHED_SUBMISSION_ID,
        correction=True,
        event_id=None,
    )
    analysis = bundle.portfolio_analyses[0]
    metrics = []
    for metric in analysis.metrics:
        if metric.metric_code == "submission_count":
            metric = metric.model_copy(
                update={
                    "count": 3,
                    "evidence_ids": [
                        *metric.evidence_ids,
                        unmatched_evidence.evidence_id,
                    ],
                }
            )
        elif metric.metric_code == "correction_submission_count":
            metric = metric.model_copy(
                update={
                    "count": 2,
                    "evidence_ids": [
                        *metric.evidence_ids,
                        unmatched_evidence.evidence_id,
                    ],
                }
            )
        elif metric.metric_code == "submission_overcount_rate_pct":
            metric = metric.model_copy(
                update={
                    "count": 2,
                    "denominator": 3,
                    "rate_pct": Decimal("66.6666666667"),
                    "evidence_ids": [
                        *metric.evidence_ids,
                        unmatched_evidence.evidence_id,
                    ],
                }
            )
        metrics.append(metric)
    expanded = analysis.model_copy(
        update={
            "submission_count": 3,
            "correction_submission_count": 2,
            "metrics": metrics,
        }
    )
    submission_anchors = [
        *[
            anchor.model_copy(update={"is_new": False})
            for anchor in bundle.submissions
        ],
        PortfolioSubmissionAnchor(
            scope=bundle.run_context.scope,
            disclosure=unmatched_submission,
            event_id=None,
            is_new=True,
        ),
    ]
    return bundle.model_copy(
        update={
            "run_context": bundle.run_context.model_copy(
                update={
                    "new_submission_ids": [UNMATCHED_SUBMISSION_ID],
                    "submission_anchor_sha256_by_id": {
                        anchor.disclosure.submission_id:
                        portfolio_submission_anchor_sha256(anchor)
                        for anchor in submission_anchors
                    },
                }
            ),
            "submissions": submission_anchors,
            "portfolio_analyses": [expanded],
            "evidence": [*bundle.evidence, unmatched_evidence],
        }
    )


def test_header_contracts_and_required_files_are_exact() -> None:
    assert OUTPUT_FILENAMES == (
        "daily_review.md",
        "analysis_findings.md",
        "portfolio_summary.csv",
        "signals.csv",
        "evidence.csv",
        "run_log.json",
    )
    assert PORTFOLIO_HEADERS == (
        "run_id",
        "scope",
        "metric_code",
        "dimension",
        "count",
        "denominator",
        "rate_pct",
        "event_ids",
        "evidence_ids",
        "notes",
    )
    assert SIGNAL_HEADERS == (
        "run_id",
        "corp_code",
        "corp_name",
        "event_id",
        "latest_rcept_no",
        "filing_date",
        "review_priority",
        "data_quality",
        "triggered_signals",
        "not_evaluated_signals",
        "warning_codes",
        "financing_amount_krw",
        "financing_to_assets_pct",
        "cb_events_365d",
        "ocf_status",
        "debt_ratio_change_pp",
        "correction_count",
        "evidence_count",
        "not_applicable_signals",
    )
    assert EVIDENCE_HEADERS == (
        "evidence_id",
        "run_id",
        "corp_code",
        "event_id",
        "claim_code",
        "source_type",
        "source_rcept_no",
        "field_or_account",
        "raw_value",
        "normalized_value",
        "unit",
        "formula",
        "result",
        "source_location",
        "confidence",
        "parent_evidence_ids",
    )


@pytest.mark.parametrize(
    ("evidence_id", "updates"),
    [
        ("EV-F1-WINDOW", {"normalized_value": 400}),
        (
            "EV-F1-HISTORY",
            {"normalized_value": date(2020, 1, 1)},
        ),
    ],
)
def test_f1_window_and_event_dates_are_revalidated_at_output(
    evidence_id: str,
    updates: dict[str, object],
) -> None:
    bundle = reporting_bundle_factory()

    with pytest.raises(OutputValidationError, match="F1"):
        validate_reporting_bundle(
            replace_evidence(bundle, evidence_id, **updates)
        )


def test_f1_count_signal_status_and_public_value_are_recomputed() -> None:
    bundle = replace_evidence(
        reporting_bundle_factory(),
        "EV-F1-COUNT",
        result=99,
    )
    result = bundle.results[0]
    signals = [
        signal.model_copy(
            update={
                "value": 99,
                "evaluation_status": EvaluationStatus.TRIGGERED,
            }
        )
        if signal.code == "F1"
        else signal
        for signal in result.signals
    ]
    forged = result.model_copy(
        update={"signals": signals, "cb_events_365d": 99}
    )

    with pytest.raises(OutputValidationError, match="F1"):
        validate_reporting_bundle(
            bundle.model_copy(update={"results": [forged]})
        )


def test_f1_count_cannot_omit_an_in_window_event_source() -> None:
    bundle = replace_evidence(
        reporting_bundle_factory(),
        "EV-F1-COUNT",
        result=1,
        parent_evidence_ids=[
            "EV-F1-CURRENT",
            "EV-F1-WINDOW",
        ],
    )
    result = bundle.results[0]
    signals = [
        signal.model_copy(
            update={
                "value": 1,
                "evaluation_status": EvaluationStatus.NOT_TRIGGERED,
            }
        )
        if signal.code == "F1"
        else signal
        for signal in result.signals
    ]
    forged = result.model_copy(
        update={"signals": signals, "cb_events_365d": 1}
    )

    with pytest.raises(OutputValidationError, match="F1"):
        validate_reporting_bundle(
            bundle.model_copy(update={"results": [forged]})
        )


def test_f1_threshold_and_status_must_match_fixed_rule() -> None:
    bundle = reporting_bundle_factory()
    result = bundle.results[0]
    signals = [
        signal.model_copy(
            update={
                "threshold": 3,
                "evaluation_status": EvaluationStatus.NOT_TRIGGERED,
            }
        )
        if signal.code == "F1"
        else signal
        for signal in result.signals
    ]

    with pytest.raises(OutputValidationError, match="F1"):
        validate_reporting_bundle(
            bundle.model_copy(
                update={
                    "results": [
                        result.model_copy(update={"signals": signals})
                    ]
                }
            )
        )


def test_safe_run_id_accepts_the_runner_timezone_form() -> None:
    run_id = "run-20260728T120405000000+0900-aca8e53f4fb9"

    assert validate_safe_run_id(run_id) == run_id


def test_output_manifest_requires_exact_safe_names_and_hashes(tmp_path: Path) -> None:
    digest = "a" * 64
    valid = OutputManifest(
        root=str(tmp_path),
        files=list(OUTPUT_FILENAMES),
        sha256_by_name={name: digest for name in OUTPUT_FILENAMES},
    )

    assert valid.path("signals.csv") == tmp_path / "signals.csv"
    moved = valid.with_root(tmp_path / "final")
    assert moved.root == str(tmp_path / "final")
    assert moved.sha256_by_name == valid.sha256_by_name

    invalid_file_sets = (
        list(OUTPUT_FILENAMES[:-1]),
        [*OUTPUT_FILENAMES, "extra.txt"],
        [*OUTPUT_FILENAMES[:-1], "../run_log.json"],
        [*OUTPUT_FILENAMES[:-1], "nested/run_log.json"],
        [*OUTPUT_FILENAMES[:-1], "signals.csv"],
    )
    for files in invalid_file_sets:
        with pytest.raises(ValidationError):
            OutputManifest(
                root=str(tmp_path),
                files=files,
                sha256_by_name={name: digest for name in files},
            )
    with pytest.raises(ValidationError):
        OutputManifest(
            root=str(tmp_path),
            files=list(OUTPUT_FILENAMES),
            sha256_by_name={name: "NOT-A-SHA" for name in OUTPUT_FILENAMES},
        )


def test_reporting_bundle_validates_cross_record_coherence() -> None:
    bundle = reporting_bundle_factory()
    assert validate_reporting_bundle(bundle) is bundle

    cross_run = bundle.model_copy(
        update={"run_log": bundle.run_log.model_copy(update={"run_id": "another-run"})}
    )
    with pytest.raises(OutputValidationError, match="run_id"):
        validate_reporting_bundle(cross_run)

    cross_case = bundle.model_copy(
        update={"run_log": bundle.run_log.model_copy(update={"case_id": "another-case"})}
    )
    with pytest.raises(OutputValidationError, match="case_id"):
        validate_reporting_bundle(cross_case)

    cross_stage_evidence = bundle.model_copy(
        update={
            "evidence": [
                bundle.evidence[0].model_copy(update={"stage": "T1"}),
                *bundle.evidence[1:],
            ]
        }
    )
    with pytest.raises(OutputValidationError, match="stage"):
        validate_reporting_bundle(cross_stage_evidence)

    missing_stage_evidence = bundle.model_copy(
        update={
            "evidence": [
                bundle.evidence[0].model_copy(update={"stage": None}),
                *bundle.evidence[1:],
            ]
        }
    )
    with pytest.raises(OutputValidationError, match="stage"):
        validate_reporting_bundle(missing_stage_evidence)


def test_triggered_signal_result_and_metric_evidence_ids_must_resolve() -> None:
    bundle = reporting_bundle_factory()
    result_missing = bundle.results[0].model_copy(
        update={"evidence_ids": [*bundle.results[0].evidence_ids, "EV-MISSING"]}
    )
    with pytest.raises(OutputValidationError, match="EV-MISSING"):
        validate_reporting_bundle(bundle.model_copy(update={"results": [result_missing]}))

    signals = list(bundle.results[0].signals)
    signals[0] = signals[0].model_copy(update={"evidence_ids": ["EV-MISSING"]})
    with pytest.raises(OutputValidationError, match="EV-MISSING"):
        validate_reporting_bundle(
            bundle.model_copy(
                update={
                    "results": [
                        bundle.results[0].model_copy(update={"signals": signals})
                    ]
                }
            )
        )

    signals = list(bundle.results[0].signals)
    signals[0] = signals[0].model_copy(update={"evidence_ids": []})
    with pytest.raises(OutputValidationError, match="triggered.*evidence"):
        validate_reporting_bundle(
            bundle.model_copy(
                update={
                    "results": [
                        bundle.results[0].model_copy(update={"signals": signals})
                    ]
                }
            )
        )

    result_without_signal_root = bundle.results[0].model_copy(
        update={
            "evidence_ids": [
                evidence_id
                for evidence_id in bundle.results[0].evidence_ids
                if evidence_id != eid("EV-F2-RATIO")
            ]
        }
    )
    with pytest.raises(OutputValidationError, match="coverage"):
        validate_reporting_bundle(
            bundle.model_copy(update={"results": [result_without_signal_root]})
        )

    signals = list(bundle.results[0].signals)
    non_triggered_index = next(
        index
        for index, signal in enumerate(signals)
        if signal.evaluation_status is EvaluationStatus.NOT_TRIGGERED
    )
    signals[non_triggered_index] = signals[non_triggered_index].model_copy(
        update={"evidence_ids": ["EV-MISSING"]}
    )
    with pytest.raises(OutputValidationError, match="EV-MISSING"):
        validate_reporting_bundle(
            bundle.model_copy(
                update={
                    "results": [
                        bundle.results[0].model_copy(update={"signals": signals})
                    ]
                }
            )
        )

    portfolio = bundle.portfolio_analyses[0]
    metrics = list(portfolio.metrics)
    metrics[0] = metrics[0].model_copy(update={"evidence_ids": ["EV-MISSING"]})
    with pytest.raises(OutputValidationError, match="EV-MISSING"):
        validate_reporting_bundle(
            bundle.model_copy(
                update={
                    "portfolio_analyses": [
                        portfolio.model_copy(update={"metrics": metrics})
                    ]
                }
            )
        )

    metrics = list(portfolio.metrics)
    metrics[0] = metrics[0].model_copy(update={"event_ids": ["event-missing"]})
    with pytest.raises(OutputValidationError, match="event-missing"):
        validate_reporting_bundle(
            bundle.model_copy(
                update={
                    "portfolio_analyses": [
                        portfolio.model_copy(update={"metrics": metrics})
                    ]
                }
            )
        )


def test_result_and_signal_evidence_are_owned_by_the_same_event_and_company() -> None:
    bundle = reporting_bundle_factory()
    foreign = [
        record.model_copy(
            update={"event_id": "foreign-event", "corp_code": "00999999"}
        )
        if record.evidence_id == eid("EV-F1-COUNT")
        else record
        for record in bundle.evidence
    ]

    with pytest.raises(OutputValidationError, match="event|company|corp"):
        validate_reporting_bundle(
            canonicalize_bundle_evidence(
                bundle.model_copy(update={"evidence": foreign})
            )
        )

    foreign_parent = [
        record.model_copy(
            update={"event_id": "foreign-event", "corp_code": "00999999"}
        )
        if record.evidence_id == eid("EV-ASSETS")
        else record
        for record in bundle.evidence
    ]
    with pytest.raises(OutputValidationError, match="parent|owner|company|corp"):
        validate_reporting_bundle(
            canonicalize_bundle_evidence(
                bundle.model_copy(update={"evidence": foreign_parent})
            )
        )


def test_portfolio_calculation_closure_must_stay_with_metric_events() -> None:
    bundle = reporting_bundle_factory()
    portfolio_root = canonicalize_evidence_record(
        evidence_record(
            "EV-PORTFOLIO",
            claim_code="PORTFOLIO_COUNT",
            result=1,
            parent_evidence_ids=["EV-SUBMISSION"],
        ).model_copy(update={"event_id": None, "corp_code": None})
    )
    analysis = bundle.portfolio_analyses[0]
    metrics = list(analysis.metrics)
    metric_index = next(
        index
        for index, metric in enumerate(metrics)
        if metric.metric_code == "signal_count_F1"
    )
    metrics[metric_index] = metrics[metric_index].model_copy(
        update={
            "event_ids": [EVENT_ID],
            "evidence_ids": [portfolio_root.evidence_id],
        }
    )
    valid = canonicalize_bundle_evidence(bundle.model_copy(
        update={
            "portfolio_analyses": [
                analysis.model_copy(update={"metrics": metrics})
            ],
            "evidence": [*bundle.evidence, portfolio_root],
        }
    ))
    assert validate_reporting_bundle(valid) is valid

    foreign_parent = canonicalize_evidence_record(
        evidence_record(
            "EV-FOREIGN",
            claim_code="FOREIGN_SOURCE",
            normalized_value=1,
        ).model_copy(
            update={"event_id": "foreign-event", "corp_code": "00999999"}
        )
    )
    invalid_root = portfolio_root.model_copy(
        update={"parent_evidence_ids": [foreign_parent.evidence_id]}
    )
    invalid = valid.model_copy(
        update={
            "evidence": [
                *bundle.evidence,
                foreign_parent,
                invalid_root,
            ]
        }
    )
    with pytest.raises(OutputValidationError, match="metric|scope|event"):
        validate_reporting_bundle(invalid)


@pytest.mark.parametrize("indirect", [False, True])
def test_submission_evidence_cannot_back_non_submission_metric(
    indirect: bool,
) -> None:
    bundle = reporting_bundle_factory()
    analysis = bundle.portfolio_analyses[0]
    metrics = list(analysis.metrics)
    event_index = next(
        index
        for index, metric in enumerate(metrics)
        if metric.metric_code == "event_count"
    )
    evidence = list(bundle.evidence)
    evidence_id = eid("EV-PORTFOLIO-ORIGINAL")
    if indirect:
        root = canonicalize_evidence_record(
            evidence_record(
                "EV-LAUNDERED-SUBMISSION",
                claim_code="PORTFOLIO_CALCULATION",
                result=1,
                parent_evidence_ids=[
                    "EV-PORTFOLIO-ORIGINAL",
                    "EV-SUBMISSION",
                ],
            ).model_copy(
                update={
                    "event_id": None,
                    "corp_code": None,
                    "submission_id": None,
                }
            )
        )
        evidence.append(root)
        evidence_id = root.evidence_id
    metrics[event_index] = metrics[event_index].model_copy(
        update={"evidence_ids": [evidence_id]}
    )

    with pytest.raises(
        OutputValidationError,
        match="cannot use submission evidence",
    ):
        validate_reporting_bundle(
            bundle.model_copy(
                update={
                    "portfolio_analyses": [
                        analysis.model_copy(update={"metrics": metrics})
                    ],
                    "evidence": evidence,
                }
            )
        )


def test_portfolio_submission_counts_are_recomputed_from_evidence() -> None:
    bundle = reporting_bundle_factory()
    analysis = bundle.portfolio_analyses[0]
    metrics = []
    for metric in analysis.metrics:
        if metric.metric_code == "submission_count":
            metric = metric.model_copy(update={"count": 999})
        elif metric.metric_code == "correction_submission_count":
            metric = metric.model_copy(update={"count": 998})
        elif metric.metric_code == "submission_overcount_rate_pct":
            metric = metric.model_copy(
                update={
                    "count": 998,
                    "denominator": 999,
                    "rate_pct": Decimal("99.8998998999"),
                }
            )
        metrics.append(metric)
    forged = analysis.model_copy(
        update={
            "submission_count": 999,
            "correction_submission_count": 998,
            "metrics": metrics,
        }
    )

    with pytest.raises(
        OutputValidationError,
        match="source evidence",
    ):
        validate_reporting_bundle(
            bundle.model_copy(update={"portfolio_analyses": [forged]})
        )


@pytest.mark.parametrize(
    "malformed_update",
    [
        {"claim_code": "GENERIC_SOURCE"},
        {"source_type": "cb_snapshot"},
        {"field_or_account": "other"},
        {
            "source_type": "cb_snapshot",
            "field_or_account": "other",
        },
        {
            "claim_code": "GENERIC_SOURCE",
            "source_type": "cb_snapshot",
            "field_or_account": "other",
        },
    ],
)
def test_malformed_submission_source_cannot_enable_consistent_undercount(
    malformed_update: dict[str, str],
) -> None:
    bundle = reporting_bundle_factory()
    bundle = replace_evidence(
        bundle,
        "EV-PORTFOLIO-CORRECTION",
        **malformed_update,
    )
    evidence = list(bundle.evidence)
    analysis = bundle.portfolio_analyses[0]
    metrics = []
    for metric in analysis.metrics:
        if metric.metric_code == "submission_count":
            metric = metric.model_copy(
                update={
                    "count": 1,
                    "evidence_ids": [eid("EV-PORTFOLIO-ORIGINAL")],
                }
            )
        elif metric.metric_code == "correction_submission_count":
            metric = metric.model_copy(
                update={
                    "count": 0,
                    "event_ids": [],
                    "evidence_ids": [],
                }
            )
        elif metric.metric_code == "events_with_correction":
            metric = metric.model_copy(
                update={
                    "count": 0,
                    "event_ids": [],
                    "evidence_ids": [],
                }
            )
        elif metric.metric_code == "submission_overcount_rate_pct":
            metric = metric.model_copy(
                update={
                    "count": 0,
                    "denominator": 1,
                    "rate_pct": Decimal("0"),
                    "evidence_ids": [eid("EV-PORTFOLIO-ORIGINAL")],
                }
            )
        metrics.append(metric)
    forged = analysis.model_copy(
        update={
            "submission_count": 1,
            "correction_submission_count": 0,
            "events_with_correction": 0,
            "metrics": metrics,
        }
    )

    with pytest.raises(
        OutputValidationError,
        match="malformed portfolio submission provenance",
    ):
        validate_reporting_bundle(
            bundle.model_copy(
                update={
                    "portfolio_analyses": [forged],
                    "evidence": evidence,
                }
            )
        )


def test_correction_submission_cannot_be_reclassified_as_original() -> None:
    bundle = replace_evidence(
        reporting_bundle_factory(),
        "EV-PORTFOLIO-CORRECTION",
        claim_code="PORTFOLIO_SUBMISSION",
    )
    forged = rewrite_correction_metrics(
        bundle,
        correction_count=0,
        correction_event_ids=[],
        correction_evidence_ids=[],
        events_with_correction=0,
    )

    with pytest.raises(
        OutputValidationError,
        match="malformed portfolio submission provenance",
    ):
        validate_reporting_bundle(forged)


def test_current_correction_submission_cannot_detach_from_its_event() -> None:
    bundle = replace_evidence(
        reporting_bundle_factory(),
        "EV-PORTFOLIO-CORRECTION",
        event_id=None,
    )
    forged = rewrite_correction_metrics(
        bundle,
        correction_count=1,
        correction_event_ids=[],
        correction_evidence_ids=["EV-PORTFOLIO-CORRECTION"],
        events_with_correction=0,
    )

    with pytest.raises(
        OutputValidationError,
        match="malformed portfolio submission provenance",
    ):
        validate_reporting_bundle(forged)


@pytest.mark.parametrize(
    "updates",
    [
        {"claim_code": "PORTFOLIO_SUBMISSION"},
        {"corp_code": "00999999"},
    ],
)
def test_eventless_correction_is_bound_to_its_typed_disclosure(
    updates: dict[str, str],
) -> None:
    bundle = eventless_correction_bundle()
    assert validate_reporting_bundle(bundle) is bundle
    forged = replace_evidence(
        bundle,
        "EV-PORTFOLIO-UNMATCHED",
        **updates,
    )
    if "claim_code" in updates:
        forged = rewrite_correction_metrics(
            forged,
            correction_count=1,
            correction_event_ids=[EVENT_ID],
            correction_evidence_ids=[
                "EV-PORTFOLIO-CORRECTION"
            ],
            events_with_correction=1,
        )

    with pytest.raises(
        OutputValidationError,
        match="malformed portfolio submission provenance",
    ):
        validate_reporting_bundle(forged)


def test_eventless_correction_evidence_cannot_be_omitted() -> None:
    bundle = eventless_correction_bundle()
    analysis = bundle.portfolio_analyses[0]
    metrics = []
    for metric in analysis.metrics:
        unmatched_evidence_id = eid("EV-PORTFOLIO-UNMATCHED")
        evidence_ids = [
            evidence_id
            for evidence_id in metric.evidence_ids
            if evidence_id != unmatched_evidence_id
        ]
        update: dict[str, object] = {"evidence_ids": evidence_ids}
        if metric.metric_code == "submission_count":
            update["count"] = 2
        elif metric.metric_code == "correction_submission_count":
            update["count"] = 1
        elif metric.metric_code == "submission_overcount_rate_pct":
            update.update(
                {
                    "count": 1,
                    "denominator": 2,
                    "rate_pct": Decimal("50"),
                }
            )
        metrics.append(metric.model_copy(update=update))
    forged_analysis = analysis.model_copy(
        update={
            "submission_count": 2,
            "correction_submission_count": 1,
            "metrics": metrics,
        }
    )
    forged = bundle.model_copy(
        update={
            "portfolio_analyses": [forged_analysis],
            "evidence": [
                record
                for record in bundle.evidence
                if record.evidence_id != unmatched_evidence_id
            ],
        }
    )

    with pytest.raises(
        OutputValidationError,
        match="malformed portfolio submission provenance",
    ):
        validate_reporting_bundle(forged)


def test_new_eventless_submission_cannot_be_removed_with_its_provenance() -> None:
    bundle = eventless_correction_bundle()
    unmatched_evidence_id = eid("EV-PORTFOLIO-UNMATCHED")
    analysis = bundle.portfolio_analyses[0]
    metrics = []
    for metric in analysis.metrics:
        evidence_ids = [
            evidence_id
            for evidence_id in metric.evidence_ids
            if evidence_id != unmatched_evidence_id
        ]
        update: dict[str, object] = {"evidence_ids": evidence_ids}
        if metric.metric_code == "submission_count":
            update["count"] = 2
        elif metric.metric_code == "correction_submission_count":
            update["count"] = 1
        elif metric.metric_code == "submission_overcount_rate_pct":
            update.update(
                {
                    "count": 1,
                    "denominator": 2,
                    "rate_pct": Decimal("50"),
                }
            )
        metrics.append(metric.model_copy(update=update))
    forged_analysis = analysis.model_copy(
        update={
            "submission_count": 2,
            "correction_submission_count": 1,
            "metrics": metrics,
        }
    )
    forged = bundle.model_copy(
        update={
            "submissions": [
                anchor.model_copy(
                    update={
                        "is_new": (
                            anchor.disclosure.submission_id
                            == ORIGINAL_SUBMISSION_ID
                        )
                    }
                )
                for anchor in bundle.submissions
                if anchor.disclosure.submission_id
                != UNMATCHED_SUBMISSION_ID
            ],
            "portfolio_analyses": [forged_analysis],
            "evidence": [
                record
                for record in bundle.evidence
                if record.evidence_id != unmatched_evidence_id
            ],
        }
    )

    with pytest.raises(OutputValidationError, match="new submissions"):
        validate_reporting_bundle(forged)


def test_correction_anchor_cannot_be_reclassified_against_report_name() -> None:
    bundle = eventless_correction_bundle()
    anchors = []
    for anchor in bundle.submissions:
        if anchor.disclosure.submission_id == UNMATCHED_SUBMISSION_ID:
            disclosure = anchor.disclosure.model_copy(
                update={
                    "raw_report_name": "전환사채권발행결정",
                    "is_correction": False,
                    "correction_kind": CorrectionKind.NONE,
                }
            )
            anchor = anchor.model_copy(update={"disclosure": disclosure})
        anchors.append(anchor)
    forged = replace_evidence(
        bundle.model_copy(update={"submissions": anchors}),
        "EV-PORTFOLIO-UNMATCHED",
        claim_code="PORTFOLIO_SUBMISSION",
    )
    forged = rewrite_correction_metrics(
        forged,
        correction_count=1,
        correction_event_ids=[EVENT_ID],
        correction_evidence_ids=["EV-PORTFOLIO-CORRECTION"],
        events_with_correction=1,
    )
    forged = canonicalize_bundle_evidence(forged)

    with pytest.raises(
        OutputValidationError,
        match="malformed portfolio submission provenance",
    ):
        validate_reporting_bundle(forged)


def test_unanchored_portfolio_submission_evidence_is_rejected() -> None:
    bundle = canonicalize_bundle_evidence(reporting_bundle_factory())
    phantom = portfolio_submission_evidence(
        "EV-PHANTOM",
        "20260711000005",
        correction=False,
        event_id=None,
    )
    forged = canonicalize_bundle_evidence(
        bundle.model_copy(
            update={"evidence": [*bundle.evidence, phantom]}
        )
    )

    with pytest.raises(
        OutputValidationError,
        match="malformed portfolio submission provenance",
    ):
        validate_reporting_bundle(forged)


def test_noncanonical_evidence_id_is_rejected() -> None:
    bundle = canonicalize_bundle_evidence(reporting_bundle_factory())
    assert validate_reporting_bundle(bundle) is bundle
    canonical_id = bundle.evidence[0].evidence_id
    forged = replace_evidence_id(
        bundle,
        canonical_id,
        "EV-NOT-CANONICAL",
    )

    with pytest.raises(OutputValidationError, match="canonical identity"):
        validate_reporting_bundle(forged)


def test_portfolio_company_count_bounds_eventless_submission_scope() -> None:
    bundle = reporting_bundle_factory()
    extra = portfolio_submission_evidence(
        "EV-PORTFOLIO-FOREIGN",
        "20260711000003",
        correction=False,
        event_id=None,
        corp_code="00999999",
    )
    analysis = bundle.portfolio_analyses[0]
    metrics = []
    for metric in analysis.metrics:
        if metric.metric_code == "submission_count":
            metric = metric.model_copy(
                update={
                    "count": 3,
                    "evidence_ids": [
                        *metric.evidence_ids,
                        extra.evidence_id,
                    ],
                }
            )
        elif metric.metric_code == "submission_overcount_rate_pct":
            metric = metric.model_copy(
                update={
                    "count": 2,
                    "denominator": 3,
                    "rate_pct": Decimal("66.6666666667"),
                    "evidence_ids": [
                        *metric.evidence_ids,
                        extra.evidence_id,
                    ],
                }
            )
        metrics.append(metric)
    mixed = analysis.model_copy(
        update={
            "company_count": 1,
            "submission_count": 3,
            "metrics": metrics,
        }
    )
    extra_disclosure = DisclosureSummary(
        submission_id="20260711000003",
        corp_code="00999999",
        corp_name="테스트기업",
        receipt_date=date(2026, 7, 11),
        raw_report_name="전환사채권발행결정",
        normalized_type="convertible_bond_issuance_decision",
        is_correction=False,
        correction_kind=CorrectionKind.NONE,
    )
    extra_anchor = PortfolioSubmissionAnchor(
        scope=bundle.run_context.scope,
        disclosure=extra_disclosure,
        event_id=None,
        is_new=False,
    )
    expanded_anchors = [*bundle.submissions, extra_anchor]
    expanded_context = bundle.run_context.model_copy(
        update={
            "submission_anchor_sha256_by_id": {
                anchor.disclosure.submission_id:
                portfolio_submission_anchor_sha256(anchor)
                for anchor in expanded_anchors
            }
        }
    )

    with pytest.raises(OutputValidationError, match="company_count"):
        validate_reporting_bundle(
            bundle.model_copy(
                update={
                    "run_context": expanded_context,
                    "submissions": expanded_anchors,
                    "portfolio_analyses": [mixed],
                    "evidence": [*bundle.evidence, extra],
                }
            )
        )


def test_evidence_ids_are_unique_and_parent_graph_resolves_without_cycles() -> None:
    bundle = reporting_bundle_factory()
    duplicate = [*bundle.evidence, bundle.evidence[0]]
    with pytest.raises(OutputValidationError, match="duplicate"):
        validate_reporting_bundle(bundle.model_copy(update={"evidence": duplicate}))

    unresolved = list(bundle.evidence)
    unresolved_index = next(
        index
        for index, record in enumerate(unresolved)
        if record.evidence_id == eid("EV-F5")
    )
    unresolved[unresolved_index] = unresolved[
        unresolved_index
    ].model_copy(
        update={"parent_evidence_ids": ["EV-MISSING"]}
    )
    with pytest.raises(OutputValidationError, match="EV-MISSING"):
        validate_reporting_bundle(bundle.model_copy(update={"evidence": unresolved}))

    cyclic = list(bundle.evidence)
    submission_index = next(
        index
        for index, record in enumerate(cyclic)
        if record.evidence_id == eid("EV-SUBMISSION")
    )
    f5_index = next(
        index
        for index, record in enumerate(cyclic)
        if record.evidence_id == eid("EV-F5")
    )
    cyclic[submission_index] = cyclic[submission_index].model_copy(
        update={
            "evidence_phase": "calculation",
            "formula": "cycle",
            "parent_evidence_ids": [eid("EV-F5")],
        }
    )
    cyclic[f5_index] = cyclic[f5_index].model_copy(
        update={"parent_evidence_ids": [eid("EV-SUBMISSION")]}
    )
    with pytest.raises(OutputValidationError, match="cycle"):
        validate_reporting_bundle(
            canonicalize_bundle_evidence(
                bundle.model_copy(update={"evidence": cyclic})
            )
        )


def test_scope_separation_rejects_mixing_but_allows_two_separate_analyses() -> None:
    bundle = reporting_bundle_factory()
    cross_scope_result = bundle.results[0].model_copy(update={"scope": AnalysisScope.PILOT})
    with pytest.raises(OutputValidationError, match="scope"):
        validate_reporting_bundle(
            bundle.model_copy(update={"results": [cross_scope_result]})
        )

    watchlist = bundle.portfolio_analyses[0]
    pilot_metrics = [
        metric.model_copy(update={"scope": AnalysisScope.PILOT})
        for metric in watchlist.metrics
    ]
    pilot = watchlist.model_copy(
        update={"scope": AnalysisScope.PILOT, "metrics": pilot_metrics}
    )
    both = bundle.model_copy(update={"portfolio_analyses": [pilot, watchlist]})
    with pytest.raises(OutputValidationError, match="scope"):
        validate_reporting_bundle(both)

    pilot_event_id = "CB-PILOT-20260710-1"
    pilot_evidence = canonicalize_evidence_record(
        evidence_record(
            "EV-PILOT",
            claim_code="PILOT_SOURCE",
            normalized_value=1,
        ).model_copy(
            update={
                "event_id": pilot_event_id,
                "corp_code": "00999999",
            }
        )
    )
    pilot_original = portfolio_submission_evidence(
        "EV-PILOT-ORIGINAL",
        "20260701000003",
        correction=False,
        event_id=pilot_event_id,
        corp_code="00999999",
    )
    pilot_correction = portfolio_submission_evidence(
        "EV-PILOT-CORRECTION",
        "20260710000004",
        correction=True,
        event_id=pilot_event_id,
        corp_code="00999999",
    )
    distinct_pilot_metrics = []
    for metric in watchlist.metrics:
        update = {
            "scope": AnalysisScope.PILOT,
            "event_ids": [pilot_event_id] if metric.event_ids else [],
            "evidence_ids": [pilot_evidence.evidence_id]
            if metric.evidence_ids
            else [],
        }
        if metric.metric_code in {
            "submission_count",
            "submission_overcount_rate_pct",
        }:
            update["evidence_ids"] = [
                pilot_original.evidence_id,
                pilot_correction.evidence_id,
            ]
        elif metric.metric_code == "correction_submission_count":
            update["evidence_ids"] = [pilot_correction.evidence_id]
        distinct_pilot_metrics.append(
            metric.model_copy(update=update)
        )
    distinct_pilot = watchlist.model_copy(
        update={
            "scope": AnalysisScope.PILOT,
            "metrics": distinct_pilot_metrics,
            "representative_event_ids": [pilot_event_id],
        }
    )
    pilot_disclosures = [
        DisclosureSummary(
            submission_id="20260701000003",
            corp_code="00999999",
            corp_name="파일럿기업",
            receipt_date=date(2026, 7, 1),
            raw_report_name="전환사채권발행결정",
            normalized_type="convertible_bond_issuance_decision",
            is_correction=False,
            correction_kind=CorrectionKind.NONE,
        ),
        DisclosureSummary(
            submission_id="20260710000004",
            corp_code="00999999",
            corp_name="파일럿기업",
            receipt_date=date(2026, 7, 10),
            raw_report_name="[기재정정]전환사채권발행결정",
            normalized_type="convertible_bond_issuance_decision",
            is_correction=True,
            correction_kind=CorrectionKind.CONTENT,
        ),
    ]
    pilot_anchors = [
        PortfolioSubmissionAnchor(
            scope=AnalysisScope.PILOT,
            disclosure=disclosure,
            event_id=pilot_event_id,
            is_new=False,
        )
        for disclosure in pilot_disclosures
    ]
    distinct_anchors = [*bundle.submissions, *pilot_anchors]
    distinct_context = bundle.run_context.model_copy(
        update={
            "submission_anchor_sha256_by_id": {
                anchor.disclosure.submission_id:
                portfolio_submission_anchor_sha256(anchor)
                for anchor in distinct_anchors
            }
        }
    )
    distinct = canonicalize_bundle_evidence(bundle.model_copy(
        update={
            "run_context": distinct_context,
            "submissions": distinct_anchors,
            "portfolio_analyses": [distinct_pilot, watchlist],
            "evidence": [
                *bundle.evidence,
                pilot_evidence,
                pilot_original,
                pilot_correction,
            ],
        }
    ))
    assert validate_reporting_bundle(distinct) is distinct

    with pytest.raises(OutputValidationError, match="duplicate scope"):
        validate_reporting_bundle(
            bundle.model_copy(update={"portfolio_analyses": [watchlist, watchlist]})
        )


def test_portfolio_summary_fields_must_match_metric_rows() -> None:
    bundle = reporting_bundle_factory()
    analysis = bundle.portfolio_analyses[0].model_copy(update={"event_count": 99})

    with pytest.raises(OutputValidationError, match="event_count"):
        validate_reporting_bundle(
            bundle.model_copy(update={"portfolio_analyses": [analysis]})
        )


def test_narrative_fallback_count_and_event_provenance_must_match_run() -> None:
    bundle = reporting_bundle_factory(extra_sentence="확인된 비율은 15.0%입니다.")
    assert validate_reporting_bundle(bundle) is bundle

    with pytest.raises(OutputValidationError, match="llm_fallback_count"):
        validate_reporting_bundle(
            bundle.model_copy(
                update={
                    "run_log": bundle.run_log.model_copy(
                        update={"llm_fallback_count": 0}
                    )
                }
            )
        )

    evidence = list(bundle.evidence)
    ratio_index = next(
        index
        for index, record in enumerate(evidence)
        if record.evidence_id == eid("EV-F2-RATIO")
    )
    evidence[ratio_index] = evidence[ratio_index].model_copy(
        update={"event_id": "another-event"}
    )
    with pytest.raises(OutputValidationError, match="narrative|owner"):
        validate_reporting_bundle(
            canonicalize_bundle_evidence(
                bundle.model_copy(update={"evidence": evidence})
            )
        )


def test_scalar_and_list_serialization_are_explicit_and_lossless() -> None:
    assert pipe_join(["F5", "F1", "F1"]) == "F1|F5"
    assert pipe_join([]) == ""
    assert csv_scalar(None) == ""
    assert csv_scalar(Decimal("15.00")) == "15.00"
    assert csv_scalar(date(2026, 7, 10)) == "2026-07-10"
    assert csv_scalar({"z": Decimal("1.20"), "a": date(2026, 1, 2)}) == (
        '{"a":"2026-01-02","z":"1.20"}'
    )
    assert csv_scalar(False) == "false"
