from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from signaldart.evidence import build_source_evidence_builder, validate_evidence_coverage
from signaldart.signal_engine import build_change_vector, evaluate_signals
from signaldart.schemas import (
    AnalysisContext,
    CBEvent,
    CorrectionChangeVector,
    EventStatus,
    SignalConfig,
    SourceLocation,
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


def corrected_event(previous, current, *, status: EventStatus = EventStatus.ACTIVE) -> CBEvent:
    return CBEvent(
        event_id="evt-001",
        corp_code="00126380",
        original_submission_id=previous.submission_id,
        latest_submission_id=current.submission_id,
        submission_ids=[previous.submission_id, current.submission_id],
        correction_count=1,
        status=status,
        latest_snapshot=current,
        snapshot_history=[previous, current],
    )


def vector_for(previous, current, *, status: EventStatus = EventStatus.ACTIVE):
    event = corrected_event(previous, current, status=status)
    preliminary = CorrectionChangeVector(
        event_id=event.event_id,
        from_submission_id=previous.submission_id,
        to_submission_id=current.submission_id,
    )
    context = AnalysisContext(
        run_id="run-signal",
        event=event,
        current_snapshot=current,
        previous_snapshot=previous,
        change_vector=preliminary,
    )
    return build_change_vector(
        event.event_id,
        previous,
        current,
        build_source_evidence_builder(context),
        signal_config(),
    )


@pytest.mark.parametrize(
    ("before", "after", "material"),
    [
        (10_000_000_000, 9_501_000_000, False),
        (10_000_000_000, 9_500_000_000, True),
        (20_000_000_000, 19_500_000_000, True),
    ],
)
def test_amount_change_uses_inclusive_relative_or_absolute_dual_threshold(
    before: int, after: int, material: bool
) -> None:
    previous = snapshot_factory("20260710000001")
    current = snapshot_factory("20260710000002")
    previous = previous.model_copy(update={"amount_krw": before})
    current = current.model_copy(update={"amount_krw": after})

    change = next(item for item in vector_for(previous, current).changes if item.field == "amount_krw")

    assert change.material is material
    assert change.absolute_change_krw == abs(after - before)


@pytest.mark.parametrize(("days", "material"), [(29, False), (30, True), (-30, True)])
def test_payment_change_uses_absolute_day_threshold(days: int, material: bool) -> None:
    previous = snapshot_factory("20260710000001")
    current = snapshot_factory("20260710000002")
    current = current.model_copy(update={"payment_date": date(2026, 7, 20).fromordinal(date(2026, 7, 20).toordinal() + days)})

    change = next(item for item in vector_for(previous, current).changes if item.field == "payment_date")

    assert change.delta_days == days
    assert change.material is material


@pytest.mark.parametrize(("previous_value", "current_value"), [(0, 1), (1, 0)])
def test_purpose_zero_to_positive_or_positive_to_zero_is_material(
    previous_value: int, current_value: int
) -> None:
    previous = snapshot_factory("20260710000001")
    current = snapshot_factory("20260710000002")
    previous = previous.model_copy(update={"use_of_proceeds": previous.use_of_proceeds.model_copy(update={"operating_krw": previous_value})})
    current = current.model_copy(update={"use_of_proceeds": current.use_of_proceeds.model_copy(update={"operating_krw": current_value})})

    change = next(item for item in vector_for(previous, current).changes if item.field == "use_of_proceeds.operating_krw")

    assert change.material is True


def test_counterparty_metadata_is_recorded_but_does_not_activate_dimension_or_f5() -> None:
    previous = snapshot_factory("20260710000001")
    current = snapshot_factory("20260710000002")
    current = current.model_copy(update={"counterparty_metadata": {"country": "US"}})

    vector = vector_for(previous, current)

    assert [item.field for item in vector.changes] == ["counterparty_metadata.country"]
    assert vector.changes[0].material is False
    assert vector.counterparty_metadata_changed is True
    assert vector.dimension_flags.counterparty is False
    assert vector.changed_dimension_count == 0


def test_collateral_change_reason_is_reported_but_not_material() -> None:
    previous = snapshot_factory("20260710000001")
    current = snapshot_factory("20260710000002")
    def with_reason(snapshot, reason: str):
        payload = snapshot.model_dump()
        payload["collateral"]["change_reason"] = reason
        payload["field_presence"]["collateral.change_reason"] = True
        payload["sources"]["collateral.change_reason"] = SourceLocation(
            source_type="dart_api", source_submission_id=snapshot.submission_id,
            source_path="cb.collateral.change_reason",
        ).model_dump()
        return type(snapshot).model_validate(payload)
    previous = with_reason(previous, "old")
    current = with_reason(current, "new")
    for snapshot in (previous, current):
        assert snapshot.collateral is not None

    change = next(item for item in vector_for(previous, current).changes if item.field == "collateral.change_reason")

    assert change.material is False


def test_withdrawal_transition_is_material() -> None:
    previous = snapshot_factory("20260710000001")
    current = snapshot_factory("20260710000002", status=EventStatus.WITHDRAWN)

    change = next(item for item in vector_for(previous, current, status=EventStatus.WITHDRAWN).changes if item.field == "status")

    assert change.direction == "withdrawn"
    assert change.material is True


def test_material_change_has_matching_before_after_sources_and_diff_calculation() -> None:
    previous = snapshot_factory("20260710000001")
    current = snapshot_factory("20260710000002").model_copy(
        update={"payment_date": date(2026, 8, 19)}
    )
    event = corrected_event(previous, current)
    provisional = CorrectionChangeVector(
        event_id=event.event_id, from_submission_id=previous.submission_id,
        to_submission_id=current.submission_id,
    )
    context = AnalysisContext(
        run_id="run-signal", event=event, current_snapshot=current,
        previous_snapshot=previous, change_vector=provisional,
    )
    evidence = build_source_evidence_builder(context)
    vector = build_change_vector(
        event.event_id, previous, current, evidence, signal_config()
    )
    result = evaluate_signals(
        context.model_copy(update={"change_vector": vector}), evidence, signal_config()
    )
    change = next(item for item in vector.changes if item.field == "payment_date")
    records = {record.evidence_id: record for record in evidence.records}

    assert {records[item].claim_code for item in change.evidence_ids} >= {
        "F5_BEFORE:payment_date", "F5_AFTER:payment_date", "F5_DIFF"
    }
    assert validate_evidence_coverage(result, list(evidence.records)) == []
