from __future__ import annotations

from datetime import date

import pytest

import signaldart.evidence as evidence
from signaldart.schemas import (
    AnalysisContext,
    AnalysisResult,
    AnalysisScope,
    DataQuality,
    EvidenceDraft,
    EvaluationStatus,
    PortfolioMetric,
    ReviewPriority,
    SignalEvaluation,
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

    assert builder.add_source(evidence_draft_factory(run_id="run-b")) == first
    with pytest.raises(evidence.DeterministicIdCollision):
        builder.add_source(evidence_draft_factory(field_or_account="payment_date", normalized_value="2026-07-20"))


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


@pytest.mark.parametrize(
    ("code", "source_claims", "calculation_claims"),
    [
        ("F1", ("F1_EVENT", "F1_EVENT"), ("F1_COUNT",)),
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
        (date(2026, 7, 1), date(2026, 7, 10))
        if code == "F1"
        else tuple(index + 1 for index in range(len(source_claims)))
    )
    sources = [
        builder.add_source(
            evidence_draft_factory(
                claim_code=claim,
                field_or_account=claim.lower(),
                normalized_value=source_values[index],
            ).model_copy(update={"event_id": f"evt-{index}" if code == "F1" else "evt-001"})
        )
        for index, claim in enumerate(source_claims)
    ]
    calculations = [
        builder.add_calculation(
            evidence_draft_factory(
                claim_code=claim,
                field_or_account=claim.lower(),
                normalized_value=None,
            ).model_copy(
                update={
                    "formula": "deterministic formula",
                    "result": len(source_claims) if claim == "F1_COUNT" else 1,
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


def test_source_builder_keeps_f1_history_complete_and_does_not_turn_unknown_into_zero() -> None:
    event = event_factory(correction_count=0)
    complete_context = AnalysisContext(
        run_id="run-a",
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
