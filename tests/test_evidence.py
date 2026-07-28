from __future__ import annotations

from datetime import date

import pytest

import signaldart.evidence as evidence
from signaldart.schemas import (
    AnalysisContext,
    AnalysisResult,
    AnalysisScope,
    CBSubmissionSnapshot,
    DataQuality,
    EvidenceDraft,
    EvaluationStatus,
    FinancialLineage,
    FinancialSnapshot,
    PortfolioMetric,
    ReviewPriority,
    SignalEvaluation,
    SourceLocation,
    WarningCode,
)
from tests.factories import event_factory


def evidence_draft_factory(
    *,
    run_id: str = "run-a",
    claim_code: str = "F2_NUMERATOR",
    field_or_account: str = "amount_krw",
    normalized_value: object = 10_000_000_000,
) -> EvidenceDraft:
    return EvidenceDraft(
        run_id=run_id,
        corp_code="00126380",
        event_id="evt-001",
        submission_id="20260710000002",
        claim_code=claim_code,
        source_type="cb_snapshot",
        source_submission_id="20260710000002",
        field_or_account=field_or_account,
        normalized_value=normalized_value,
        unit="KRW",
    )


def analysis_result_factory(
    signals: list[SignalEvaluation], *, correction_count: int = 0
) -> AnalysisResult:
    return AnalysisResult(
        event_id="evt-001",
        scope=AnalysisScope.WATCHLIST,
        corp_code="00126380",
        corp_name="Example Corp",
        latest_submission_id="20260710000002",
        filing_date=date(2026, 7, 10),
        review_priority=ReviewPriority.INFO,
        data_quality=DataQuality.COMPLETE,
        signals=signals,
        correction_count=correction_count,
    )


def test_same_canonical_fact_has_a_stable_id_across_runs() -> None:
    first = evidence_draft_factory(run_id="run-a")
    second = evidence_draft_factory(run_id="run-b")

    assert first.canonical_key() == second.canonical_key()
    assert evidence.make_evidence_id(first.canonical_key()) == evidence.make_evidence_id(
        second.canonical_key()
    )


def test_short_hash_collision_rejects_different_canonical_payloads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evidence, "_short_hash", lambda _: "fixed")
    builder = evidence.EvidenceBuilder(run_id="run-a")
    first = builder.add_source(evidence_draft_factory())

    assert builder.add_source(evidence_draft_factory()) == first
    with pytest.raises(evidence.DeterministicIdCollision):
        builder.add_source(evidence_draft_factory(field_or_account="payment_date", normalized_value="2026-07-20"))


def test_builder_rejects_a_draft_from_another_run() -> None:
    builder = evidence.EvidenceBuilder(run_id="run-a")

    with pytest.raises(ValueError, match="run_id"):
        builder.add_source(evidence_draft_factory(run_id="run-b"))


def test_calculation_requires_registered_source_phase_parents_in_order() -> None:
    builder = evidence.EvidenceBuilder(run_id="run-a", replay_stage="T2")
    with pytest.raises(evidence.EvidenceReferenceError):
        builder.add_calculation(evidence_draft_factory(claim_code="F2_RATIO"), ("EV-missing",))

    source = builder.add_source(evidence_draft_factory())
    calculation = builder.add_calculation(
        evidence_draft_factory(claim_code="F2_RATIO", field_or_account="amount_over_assets"),
        (source.evidence_id,),
    )
    with pytest.raises(evidence.EvidenceReferenceError):
        builder.add_calculation(evidence_draft_factory(claim_code="F2_REUSE"), (calculation.evidence_id,))

    assert calculation.evidence_phase == "calculation"
    assert calculation.stage == "T2"
    assert calculation.parent_evidence_ids == [source.evidence_id]
    assert [record.evidence_phase for record in builder.records] == ["source", "calculation"]


def test_calculation_rejects_an_empty_source_parent_set() -> None:
    builder = evidence.EvidenceBuilder(run_id="run-a")
    draft = evidence_draft_factory(
        claim_code="F2_RATIO", field_or_account="amount_over_assets", normalized_value=None
    ).model_copy(update={"formula": "amount/assets", "result": "10.0"})

    with pytest.raises(evidence.EvidenceReferenceError):
        builder.add_calculation(draft, ())


def test_calculation_parent_ids_are_sorted_deduplicated_and_idempotent() -> None:
    builder = evidence.EvidenceBuilder(run_id="run-a")
    amount = builder.add_source(evidence_draft_factory())
    assets = builder.add_source(
        evidence_draft_factory(
            claim_code="F2_DENOMINATOR",
            field_or_account="assets_current",
            normalized_value=100_000_000_000,
        )
    )
    draft = evidence_draft_factory(
        claim_code="F2_RATIO", field_or_account="amount_over_assets", normalized_value=None
    ).model_copy(update={"formula": "amount/assets", "result": "10.0"})

    first = builder.add_calculation(
        draft, (assets.evidence_id, amount.evidence_id, assets.evidence_id)
    )
    second = builder.add_calculation(draft, (amount.evidence_id, assets.evidence_id))

    assert first == second
    assert first.parent_evidence_ids == sorted(
        {amount.evidence_id, assets.evidence_id}
    )


def test_triggered_f2_requires_semantic_sources_and_formula_result() -> None:
    builder = evidence.EvidenceBuilder(run_id="run-a")
    amount = builder.add_source(evidence_draft_factory(claim_code="F2_NUMERATOR"))
    result = analysis_result_factory(
        [
            SignalEvaluation(
                code="F2",
                evaluation_status=EvaluationStatus.TRIGGERED,
                evidence_ids=[amount.evidence_id],
            )
        ]
    )

    assert evidence.validate_evidence_coverage(result, list(builder.records)) == [
        WarningCode.EVIDENCE_COVERAGE_MISSING
    ]

    assets = builder.add_source(
        evidence_draft_factory(
            claim_code="F2_DENOMINATOR",
            field_or_account="assets_current",
            normalized_value=100_000_000_000,
        )
    )
    ratio = builder.add_calculation(
        evidence_draft_factory(
            claim_code="F2_RATIO",
            field_or_account="amount_over_assets",
            normalized_value=None,
        ).model_copy(update={"formula": "amount_krw / assets_current * 100", "result": "10.0"}),
        (amount.evidence_id, assets.evidence_id),
    )
    complete = result.model_copy(
        update={"signals": [result.signals[0].model_copy(update={"evidence_ids": [ratio.evidence_id]})]}
    )
    assert evidence.validate_evidence_coverage(complete, list(builder.records)) == []


def test_coverage_rejects_a_calculation_phase_record_used_as_a_source_root() -> None:
    builder = evidence.EvidenceBuilder(run_id="run-a")
    amount = builder.add_source(evidence_draft_factory(claim_code="F2_NUMERATOR"))
    assets = builder.add_source(
        evidence_draft_factory(
            claim_code="F2_DENOMINATOR",
            field_or_account="assets_current",
            normalized_value=100_000_000_000,
        )
    )
    ratio = builder.add_calculation(
        evidence_draft_factory(
            claim_code="F2_RATIO", field_or_account="amount_over_assets", normalized_value=None
        ).model_copy(update={"formula": "amount/assets", "result": "10.0"}),
        (amount.evidence_id, assets.evidence_id),
    )
    malformed_records = [
        record.model_copy(update={"evidence_phase": "calculation"})
        if record.evidence_id == amount.evidence_id
        else record
        for record in builder.records
    ]
    result = analysis_result_factory(
        [
            SignalEvaluation(
                code="F2",
                evaluation_status=EvaluationStatus.TRIGGERED,
                evidence_ids=[ratio.evidence_id],
            )
        ]
    )

    assert evidence.validate_evidence_coverage(result, malformed_records) == [
        WarningCode.EVIDENCE_COVERAGE_MISSING
    ]


@pytest.mark.parametrize(
    ("code", "source_claims", "calculation_claims"),
    [
        (
            "F1",
            ("F1_WINDOW", "F1_EVENT", "F1_EVENT"),
            ("F1_COUNT",),
        ),
        ("F3", ("F3_CURRENT", "F3_PRIOR"), ("F3_RESULT",)),
        (
            "F4",
            (
                "F4_CURRENT_LIABILITIES",
                "F4_CURRENT_EQUITY",
                "F4_PRIOR_LIABILITIES",
                "F4_PRIOR_EQUITY",
            ),
            ("F4_CURRENT_RATIO", "F4_PRIOR_RATIO", "F4_DELTA_PP"),
        ),
        ("F5", ("F5_BEFORE:payment_date", "F5_AFTER:payment_date"), ("F5_DIFF",)),
    ],
)
def test_triggered_signal_requires_complete_semantic_parent_chain(
    code: str, source_claims: tuple[str, ...], calculation_claims: tuple[str, ...]
) -> None:
    builder = evidence.EvidenceBuilder(run_id="run-a")
    source_values = (
        (365, date(2026, 7, 1), date(2026, 7, 10))
        if code == "F1"
        else tuple(index + 1 for index in range(len(source_claims)))
    )
    sources = [
        builder.add_source(
            evidence_draft_factory(
                claim_code=claim,
                field_or_account="payment_date" if code == "F5" else claim.lower(),
                normalized_value=source_values[index],
            ).model_copy(update={"event_id": f"evt-{index}" if code == "F1" else "evt-001"})
        )
        for index, claim in enumerate(source_claims)
    ]
    calculations = [
        builder.add_calculation(
            evidence_draft_factory(
                claim_code=claim,
                field_or_account="payment_date" if code == "F5" else claim.lower(),
                normalized_value=None,
            ).model_copy(
                update={
                    "formula": "deterministic formula",
                    "result": (
                        sum(
                            item == "F1_EVENT"
                            for item in source_claims
                        )
                        if claim == "F1_COUNT"
                        else {"material": True}
                        if claim == "F5_DIFF"
                        else 1
                    ),
                }
            ),
            tuple(source.evidence_id for source in sources),
        )
        for claim in calculation_claims
    ]
    result = analysis_result_factory(
        [
            SignalEvaluation(
                code=code,
                evaluation_status=EvaluationStatus.TRIGGERED,
                evidence_ids=[calculation.evidence_id for calculation in calculations],
            )
        ],
        correction_count=1 if code == "F5" else 0,
    )

    assert evidence.validate_evidence_coverage(result, list(builder.records)) == []


def test_triggered_f1_rejects_one_event_and_unparented_counted_event() -> None:
    builder = evidence.EvidenceBuilder(run_id="run-a")
    first = builder.add_source(
        evidence_draft_factory(claim_code="F1_EVENT", normalized_value=date(2026, 7, 1))
        .model_copy(update={"event_id": "evt-a"})
    )
    second = builder.add_source(
        evidence_draft_factory(claim_code="F1_EVENT", normalized_value=date(2026, 7, 10))
        .model_copy(update={"event_id": "evt-b"})
    )
    one_count = builder.add_calculation(
        evidence_draft_factory(claim_code="F1_COUNT", normalized_value=None)
        .model_copy(update={"formula": "distinct event count", "result": 1}),
        (first.evidence_id,),
    )
    one_event_result = analysis_result_factory(
        [
            SignalEvaluation(
                code="F1",
                evaluation_status=EvaluationStatus.TRIGGERED,
                evidence_ids=[one_count.evidence_id],
            )
        ]
    )
    assert evidence.validate_evidence_coverage(
        one_event_result, list(builder.records)
    ) == [WarningCode.EVIDENCE_COVERAGE_MISSING]

    two_count_missing_parent = one_count.model_copy(
        update={"result": 2}
    )
    malformed_records = [
        two_count_missing_parent if record.evidence_id == one_count.evidence_id else record
        for record in builder.records
    ]
    unparented_result = one_event_result.model_copy(
        update={
            "signals": [
                one_event_result.signals[0].model_copy(
                    update={"evidence_ids": [one_count.evidence_id, second.evidence_id]}
                )
            ]
        }
    )
    assert evidence.validate_evidence_coverage(
        unparented_result, malformed_records
    ) == [WarningCode.EVIDENCE_COVERAGE_MISSING]


def test_f5_coverage_rejects_cross_field_before_after_pair() -> None:
    builder = evidence.EvidenceBuilder(run_id="run-a")
    before = builder.add_source(
        evidence_draft_factory(
            claim_code="F5_BEFORE:amount_krw",
            field_or_account="amount_krw",
            normalized_value=10_000_000_000,
        )
    )
    after = builder.add_source(
        evidence_draft_factory(
            claim_code="F5_AFTER:payment_date",
            field_or_account="payment_date",
            normalized_value=date(2026, 8, 1),
        )
    )
    diff = builder.add_calculation(
        evidence_draft_factory(
            claim_code="F5_DIFF", field_or_account="amount_krw", normalized_value=None
        ).model_copy(update={"formula": "after-before", "result": 1}),
        (before.evidence_id, after.evidence_id),
    )
    result = analysis_result_factory(
        [
            SignalEvaluation(
                code="F5",
                evaluation_status=EvaluationStatus.TRIGGERED,
                evidence_ids=[diff.evidence_id],
            )
        ],
        correction_count=1,
    )

    assert evidence.validate_evidence_coverage(result, list(builder.records)) == [
        WarningCode.EVIDENCE_COVERAGE_MISSING
    ]


def test_f5_coverage_requires_every_material_diff_chain() -> None:
    builder = evidence.EvidenceBuilder(run_id="run-a")
    amount_before = builder.add_source(
        evidence_draft_factory(
            claim_code="F5_BEFORE:amount_krw",
            field_or_account="amount_krw",
            normalized_value=10_000_000_000,
        )
    )
    amount_after = builder.add_source(
        evidence_draft_factory(
            claim_code="F5_AFTER:amount_krw",
            field_or_account="amount_krw",
            normalized_value=9_000_000_000,
        )
    )
    payment_after = builder.add_source(
        evidence_draft_factory(
            claim_code="F5_AFTER:payment_date",
            field_or_account="payment_date",
            normalized_value=date(2026, 8, 20),
        )
    )
    amount_diff = builder.add_calculation(
        evidence_draft_factory(
            claim_code="F5_DIFF",
            field_or_account="amount_krw",
            normalized_value=None,
        ).model_copy(
            update={
                "formula": "absolute_change_krw = abs(after - before)",
                "result": {"absolute_change_krw": 1_000_000_000, "material": True},
            }
        ),
        (amount_before.evidence_id, amount_after.evidence_id),
    )
    payment_diff = builder.add_calculation(
        evidence_draft_factory(
            claim_code="F5_DIFF",
            field_or_account="payment_date",
            normalized_value=None,
        ).model_copy(
            update={
                "formula": "delta_days = (after - before).days",
                "result": {"delta_days": 31, "material": True},
            }
        ),
        (payment_after.evidence_id,),
    )
    result = analysis_result_factory(
        [
            SignalEvaluation(
                code="F5",
                evaluation_status=EvaluationStatus.TRIGGERED,
                evidence_ids=[amount_diff.evidence_id, payment_diff.evidence_id],
            )
        ],
        correction_count=1,
    )

    assert evidence.validate_evidence_coverage(
        result, list(builder.records)
    ) == [WarningCode.EVIDENCE_COVERAGE_MISSING]


def test_source_builder_keeps_f1_history_complete_and_does_not_turn_unknown_into_zero() -> None:
    event = event_factory(correction_count=0)
    complete_context = AnalysisContext(
        run_id="run-a",
        scope=AnalysisScope.WATCHLIST,
        corp_name="Example Corp",
        event=event,
        current_snapshot=event.latest_snapshot,
        recent_events=[event],
        recent_event_count=1,
        f1_history_complete=True,
    )
    incomplete_context = complete_context.model_copy(
        update={"f1_history_complete": False, "recent_event_count": 0}
    )

    assert any(
        record.claim_code == "F1_EVENT"
        for record in evidence.build_evidence(complete_context)
    )
    assert not any(
        record.claim_code == "F1_EVENT"
        for record in evidence.build_evidence(incomplete_context)
    )


def test_source_builder_does_not_fabricate_source_for_unresolved_conflict() -> None:
    event = event_factory(correction_count=0)
    payload = event.latest_snapshot.model_dump()
    payload["amount_krw"] = None
    payload["sources"].pop("amount_krw")
    payload["conflicts"] = [
        {
            "field_path": "amount_krw",
            "structured_candidate": {
                "value": 10_000_000_000,
                "source": {
                    "source_type": "cb_api",
                    "source_submission_id": event.latest_submission_id,
                    "source_path": "cb.amount_krw",
                },
            },
            "document_candidate": {
                "value": 9_000_000_000,
                "source": {
                    "source_type": "document",
                    "source_submission_id": event.latest_submission_id,
                    "page": 3,
                },
            },
        }
    ]
    payload["warning_codes"] = [WarningCode.STRUCTURED_DOCUMENT_CONFLICT]
    conflicted = CBSubmissionSnapshot.model_validate(payload)
    conflicted_event = event.model_copy(
        update={"latest_snapshot": conflicted, "snapshot_history": [conflicted]}
    )
    context = AnalysisContext(
        run_id="run-a",
        scope=AnalysisScope.WATCHLIST,
        corp_name="Example Corp",
        event=conflicted_event,
        current_snapshot=conflicted,
        f1_history_complete=False,
    )

    records = evidence.build_evidence(context)
    assert not any(record.field_or_account == "amount_krw" for record in records)
    assert not any(record.claim_code == "F2_NUMERATOR" for record in records)


def test_source_builder_skips_present_but_blank_adopted_field() -> None:
    event = event_factory(correction_count=0)
    assert event.latest_snapshot.field_presence["use_of_proceeds.other_krw"] is True
    assert "use_of_proceeds.other_krw" in event.latest_snapshot.sources
    assert event.latest_snapshot.use_of_proceeds.other_krw is None
    context = AnalysisContext(
        run_id="run-a",
        scope=AnalysisScope.WATCHLIST,
        corp_name="Example Corp",
        event=event,
        current_snapshot=event.latest_snapshot,
        f1_history_complete=False,
    )

    records = evidence.build_evidence(context)
    assert not any(
        record.field_or_account == "use_of_proceeds.other_krw"
        for record in records
    )


@pytest.mark.parametrize("blank_value", ["", "  \t\r\n"])
def test_source_builder_skips_empty_or_whitespace_strings_but_keeps_zero_and_false(
    blank_value: str,
) -> None:
    event = event_factory(correction_count=0)
    snapshot_payload = event.latest_snapshot.model_dump()
    snapshot_payload["counterparty_entity"] = blank_value
    blank_snapshot = CBSubmissionSnapshot.model_validate(snapshot_payload)
    blank_event = event.model_copy(
        update={"latest_snapshot": blank_snapshot, "snapshot_history": [blank_snapshot]}
    )
    context = AnalysisContext(
        run_id="run-a",
        scope=AnalysisScope.WATCHLIST,
        corp_name="Example Corp",
        event=blank_event,
        current_snapshot=blank_snapshot,
        f1_history_complete=False,
    )

    records = evidence.build_evidence(context)
    fields = {record.field_or_account: record.normalized_value for record in records}
    assert "counterparty_entity" not in fields
    assert fields["use_of_proceeds.operating_krw"] == 0
    assert fields["collateral.exists"] is False


def test_full_source_builder_order_is_stable_for_reordered_history() -> None:
    current = event_factory(
        correction_count=0,
        event_id="evt-current",
        receipt_date=date(2026, 7, 10),
        submission_prefix="202607100000",
    )
    prior = event_factory(
        correction_count=0,
        event_id="evt-prior",
        receipt_date=date(2026, 1, 10),
        submission_prefix="202601100000",
    )
    location = SourceLocation(
        source_type="financial_api",
        source_submission_id="20260401000001",
        source_path="rows.assets",
    )
    financial = FinancialSnapshot(
        corp_code="00126380",
        as_of_filing_date=date(2026, 7, 10),
        financial_receipt_date=date(2026, 4, 1),
        financial_submission_id="20260401000001",
        business_year=2026,
        report_code="11013",
        fs_div="CFS",
        currency="KRW",
        assets_current=100_000_000_000,
        lineage=[
            FinancialLineage(
                concept="assets_current",
                account_id="ifrs-full_Assets",
                account_nm="Assets",
                amount_field="thstrm_amount",
                raw_value="100000000000",
                normalized_value=100_000_000_000,
                currency="KRW",
                source_submission_id="20260401000001",
                source_location=location,
                report_code="11013",
                fs_div="CFS",
                period_role="current",
                period_type="instant",
                period_start_date=None,
                period_end_date=date(2026, 3, 31),
            )
        ],
    )

    def context(history: list) -> AnalysisContext:
        return AnalysisContext(
            run_id="run-a",
            scope=AnalysisScope.WATCHLIST,
            corp_name="Example Corp",
            event=current,
            current_snapshot=current.latest_snapshot,
            financial_snapshot=financial,
            recent_event_count=2,
            recent_events=history,
            f1_history_complete=True,
        )

    first = evidence.build_source_evidence_builder(context([prior, current]))
    second = evidence.build_source_evidence_builder(context([current, prior]))
    assert [record.evidence_id for record in first.records] == [
        record.evidence_id for record in second.records
    ]
    assert [record.evidence_phase for record in first.records] == [
        "source"
    ] * len(first.records)


def test_portfolio_metric_coverage_requires_sorted_event_ids_and_existing_evidence() -> None:
    builder = evidence.EvidenceBuilder(run_id="run-a")
    source = builder.add_source(evidence_draft_factory(claim_code="PORTFOLIO_EVENT"))
    metric = PortfolioMetric(
        run_id="run-a",
        scope=AnalysisScope.WATCHLIST,
        metric_code="event_count",
        event_ids=["evt-b", "evt-a"],
        evidence_ids=[source.evidence_id],
    )

    assert evidence.validate_portfolio_metric_evidence_coverage(metric, list(builder.records)) == [
        WarningCode.EVIDENCE_COVERAGE_MISSING
    ]


def test_portfolio_metric_with_events_requires_source_and_calculation_for_every_event() -> None:
    builder = evidence.EvidenceBuilder(run_id="run-a")
    event_a = builder.add_source(
        evidence_draft_factory(claim_code="PORTFOLIO_EVENT")
        .model_copy(update={"event_id": "evt-a"})
    )
    event_b = builder.add_source(
        evidence_draft_factory(claim_code="PORTFOLIO_EVENT", normalized_value=2)
        .model_copy(update={"event_id": "evt-b"})
    )
    calculation = builder.add_calculation(
        evidence_draft_factory(
            claim_code="PORTFOLIO_METRIC", field_or_account="event_count", normalized_value=None
        ).model_copy(
            update={
                "event_id": None,
                "formula": "count(distinct event_id)",
                "result": 2,
            }
        ),
        (event_a.evidence_id,),
    )
    empty = PortfolioMetric(
        run_id="run-a",
        scope=AnalysisScope.WATCHLIST,
        metric_code="event_count",
        event_ids=["evt-a", "evt-b"],
        evidence_ids=[],
    )
    missing_event = empty.model_copy(
        update={"evidence_ids": [calculation.evidence_id]}
    )

    assert evidence.validate_portfolio_metric_evidence_coverage(
        empty, list(builder.records)
    ) == [WarningCode.EVIDENCE_COVERAGE_MISSING]
    assert evidence.validate_portfolio_metric_evidence_coverage(
        missing_event, list(builder.records)
    ) == [WarningCode.EVIDENCE_COVERAGE_MISSING]

    complete_calculation = calculation.model_copy(
        update={
            "parent_evidence_ids": sorted(
                [event_a.evidence_id, event_b.evidence_id]
            )
        }
    )
    complete_records = [
        complete_calculation
        if record.evidence_id == calculation.evidence_id
        else record
        for record in builder.records
    ]
    complete = empty.model_copy(
        update={"evidence_ids": [calculation.evidence_id]}
    )
    assert evidence.validate_portfolio_metric_evidence_coverage(
        complete, complete_records
    ) == []


def test_zero_event_portfolio_metric_may_have_no_evidence() -> None:
    metric = PortfolioMetric(
        run_id="run-a",
        scope=AnalysisScope.WATCHLIST,
        metric_code="event_count",
        count=0,
        event_ids=[],
        evidence_ids=[],
    )

    assert evidence.validate_portfolio_metric_evidence_coverage(metric, []) == []
