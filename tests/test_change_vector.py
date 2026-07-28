from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from signaldart.evidence import EvidenceBuilder, build_source_evidence_builder, validate_evidence_coverage
from signaldart.signal_engine import build_change_vector, evaluate_signals
from signaldart.schemas import (
    AnalysisContext,
    AnalysisScope,
    CBEvent,
    CBSubmissionSnapshot,
    CorrectionChangeVector,
    EvidenceDraft,
    EventStatus,
    SignalConfig,
    SourceLocation,
    WarningCode,
)
from tests.factories import snapshot_factory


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
        scope=AnalysisScope.WATCHLIST,
        corp_name="Example Corp",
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


def with_values(
    snapshot: CBSubmissionSnapshot,
    values: dict[str, object],
    *,
    warning_codes: list[WarningCode] | None = None,
) -> CBSubmissionSnapshot:
    payload = snapshot.model_dump()
    for path, value in values.items():
        target = payload
        segments = path.split(".")
        for segment in segments[:-1]:
            target = target[segment]
        target[segments[-1]] = value
        payload["field_presence"][path] = True
        payload["sources"][path] = SourceLocation(
            source_type="dart_api",
            source_submission_id=snapshot.submission_id,
            source_path=f"cb.{path}",
        ).model_dump()
    if warning_codes is not None:
        payload["warning_codes"] = warning_codes
    return CBSubmissionSnapshot.model_validate(payload)


def without_field(snapshot: CBSubmissionSnapshot, path: str) -> CBSubmissionSnapshot:
    payload = snapshot.model_dump()
    target = payload
    segments = path.split(".")
    for segment in segments[:-1]:
        target = target[segment]
    target[segments[-1]] = {} if path == "counterparty_metadata" else None
    payload["field_presence"][path] = False
    payload["sources"].pop(path, None)
    return CBSubmissionSnapshot.model_validate(payload)


def complete_purpose(snapshot: CBSubmissionSnapshot, facility: int, operating: int) -> CBSubmissionSnapshot:
    return with_values(snapshot, {
        "use_of_proceeds.facility_krw": facility,
        "use_of_proceeds.business_acquisition_krw": 0,
        "use_of_proceeds.operating_krw": operating,
        "use_of_proceeds.debt_repayment_krw": 0,
        "use_of_proceeds.other_securities_acquisition_krw": 0,
        "use_of_proceeds.other_krw": 0,
    })


@pytest.mark.parametrize(
    ("before", "after", "material"),
    [
        (10_000_000_000, 9_500_000_001, False),
        (10_000_000_000, 9_500_000_000, True),
        (9_000_000_000, 8_550_000_000, True),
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


def test_zero_prior_amount_uses_absolute_rule_without_dividing() -> None:
    previous = snapshot_factory("20260710000001").model_copy(update={"amount_krw": 0})
    current = snapshot_factory("20260710000002").model_copy(update={"amount_krw": 500_000_000})

    change = next(item for item in vector_for(previous, current).changes if item.field == "amount_krw")

    assert change.relative_change_pct is None
    assert change.absolute_change_krw == 500_000_000
    assert change.material is True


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


@pytest.mark.parametrize(("after_facility", "expected"), [(599, False), (600, True)])
def test_purpose_share_delta_uses_inclusive_ten_percentage_points(
    after_facility: int, expected: bool
) -> None:
    previous = complete_purpose(snapshot_factory("20260710000001"), 500, 500)
    current = complete_purpose(
        snapshot_factory("20260710000002"), after_facility, 1000 - after_facility
    )

    change = next(
        item for item in vector_for(previous, current).changes
        if item.field == "use_of_proceeds.facility_krw"
    )

    assert change.material is expected


def test_purpose_sum_mismatch_retains_change_but_blocks_share_materiality() -> None:
    previous = complete_purpose(snapshot_factory("20260710000001"), 500, 500)
    current = complete_purpose(snapshot_factory("20260710000002"), 600, 400)
    current = current.model_copy(update={"warning_codes": [WarningCode.PURPOSE_SUM_MISMATCH]})

    vector = vector_for(previous, current)
    change = next(item for item in vector.changes if item.field == "use_of_proceeds.facility_krw")

    assert change.material is False
    assert "use_of_proceeds.facility_krw" in [item.field for item in vector.changes]
    assert "use_of_proceeds.facility_krw" in vector.incomplete_comparison_fields


def test_purpose_share_change_marks_a_component_missing_on_both_sides_incomplete() -> None:
    previous = without_field(
        complete_purpose(snapshot_factory("20260710000001"), 500, 500),
        "use_of_proceeds.other_krw",
    )
    current = without_field(
        complete_purpose(snapshot_factory("20260710000002"), 600, 400),
        "use_of_proceeds.other_krw",
    )

    vector = vector_for(previous, current)
    purpose_changes = [
        change
        for change in vector.changes
        if change.field
        in {
            "use_of_proceeds.facility_krw",
            "use_of_proceeds.operating_krw",
        }
    ]

    assert purpose_changes
    assert not any(change.material for change in purpose_changes)
    assert (
        "use_of_proceeds.other_krw"
        in vector.incomplete_comparison_fields
    )


def test_nonpositive_purpose_total_keeps_zero_crossing_material_but_incomplete() -> None:
    previous = complete_purpose(snapshot_factory("20260710000001"), 0, 0)
    current = complete_purpose(snapshot_factory("20260710000002"), 1, 0)

    vector = vector_for(previous, current)
    change = next(
        item
        for item in vector.changes
        if item.field == "use_of_proceeds.facility_krw"
    )

    assert change.material is True
    assert change.field in vector.incomplete_comparison_fields


def test_large_purpose_amount_change_below_share_threshold_is_not_material() -> None:
    previous = complete_purpose(
        snapshot_factory("20260710000001"), 5_000_000_000, 5_000_000_000
    )
    current = complete_purpose(
        snapshot_factory("20260710000002"), 5_500_000_000, 4_500_000_000
    )

    change = next(
        item for item in vector_for(previous, current).changes
        if item.field == "use_of_proceeds.facility_krw"
    )

    assert change.absolute_change_krw == 500_000_000
    assert change.material is False


@pytest.mark.parametrize(
    "path", ["payment_date", "use_of_proceeds.operating_krw"]
)
def test_one_sided_present_field_is_preserved_as_incomplete_not_a_change(
    path: str,
) -> None:
    previous = snapshot_factory("20260710000001")
    current = without_field(snapshot_factory("20260710000002"), path)

    vector = vector_for(previous, current)

    assert not any(item.field == path for item in vector.changes)
    assert vector.incomplete_comparison_fields == [path]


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


def test_known_null_counterparty_metadata_is_incomplete_not_a_change() -> None:
    previous_payload = snapshot_factory("20260710000001").model_dump()
    previous_payload["counterparty_metadata"] = {}
    previous_payload["field_presence"]["counterparty_metadata"] = True
    previous_payload["raw_values"]["counterparty_metadata"] = None
    previous_payload["sources"]["counterparty_metadata"] = SourceLocation(
        source_type="document_ai",
        source_submission_id="20260710000002",
        source_path="document.changed_fields.counterparty_metadata.before",
    ).model_dump()
    previous = CBSubmissionSnapshot.model_validate(previous_payload)
    current = with_values(
        snapshot_factory("20260710000002"),
        {"counterparty_metadata": {"country": "KR"}},
    )

    vector = vector_for(previous, current)

    assert not any(
        item.field.startswith("counterparty_metadata")
        for item in vector.changes
    )
    assert vector.incomplete_comparison_fields == [
        "counterparty_metadata"
    ]
    assert vector.counterparty_metadata_changed is False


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


def test_source_less_cancelled_event_status_uses_explicit_registered_event_roots() -> None:
    previous = snapshot_factory("20260710000001", status=None)
    current = snapshot_factory("20260710000002", status=None)
    event = corrected_event(previous, current, status=EventStatus.CANCELLED)
    preliminary = CorrectionChangeVector(
        event_id=event.event_id, from_submission_id=previous.submission_id,
        to_submission_id=current.submission_id,
    )
    context = AnalysisContext(
        run_id="run-signal", scope=AnalysisScope.WATCHLIST, corp_name="Example Corp",
        event=event, current_snapshot=current, previous_snapshot=previous,
        change_vector=preliminary,
    )
    evidence = build_source_evidence_builder(context)
    before = evidence.add_source(EvidenceDraft(
        run_id="run-signal", corp_code=event.corp_code, event_id=event.event_id,
        submission_id=previous.submission_id, claim_code="F5_BEFORE:status",
        source_type="event_registry", source_submission_id=previous.submission_id,
        field_or_account="status", normalized_value=EventStatus.ACTIVE,
    ))
    after = evidence.add_source(EvidenceDraft(
        run_id="run-signal", corp_code=event.corp_code, event_id=event.event_id,
        submission_id=current.submission_id, claim_code="F5_AFTER:status",
        source_type="disclosure_registry", source_submission_id=current.submission_id,
        field_or_account="status", normalized_value=EventStatus.CANCELLED,
    ))

    vector = build_change_vector(
        event.event_id, previous, current, evidence, signal_config(),
        previous_event_status=EventStatus.ACTIVE,
        current_event_status=EventStatus.CANCELLED,
        event_status_source_ids=(before.evidence_id, after.evidence_id),
        event=event,
    )

    change = next(item for item in vector.changes if item.field == "status")
    assert change.direction == "cancelled"
    assert change.material is True


@pytest.mark.parametrize(
    ("side", "overrides"),
    [
        ("before", {"normalized_value": EventStatus.CANCELLED}),
        ("after", {"normalized_value": EventStatus.ACTIVE}),
        ("after", {"event_id": "evt-other"}),
        ("after", {"corp_code": "99999999"}),
        ("after", {"submission_id": "20260710000003"}),
        ("after", {"source_submission_id": "20260710000003"}),
        ("after", {"source_type": "invented_registry"}),
        ("after", {"result": EventStatus.ACTIVE}),
    ],
)
def test_explicit_status_transition_rejects_unbound_source_roots(
    side: str, overrides: dict[str, object]
) -> None:
    previous = snapshot_factory("20260710000001", status=None)
    current = snapshot_factory("20260710000002", status=None)
    event = corrected_event(previous, current, status=EventStatus.CANCELLED)
    evidence = EvidenceBuilder(run_id="run-signal")
    before_payload: dict[str, object] = {
        "run_id": "run-signal",
        "corp_code": event.corp_code,
        "event_id": event.event_id,
        "submission_id": previous.submission_id,
        "claim_code": "F5_BEFORE:status",
        "source_type": "event_registry",
        "source_submission_id": previous.submission_id,
        "field_or_account": "status",
        "normalized_value": EventStatus.ACTIVE,
    }
    after_payload: dict[str, object] = {
        "run_id": "run-signal",
        "corp_code": event.corp_code,
        "event_id": event.event_id,
        "submission_id": current.submission_id,
        "claim_code": "F5_AFTER:status",
        "source_type": "disclosure_registry",
        "source_submission_id": current.submission_id,
        "field_or_account": "status",
        "normalized_value": EventStatus.CANCELLED,
    }
    (before_payload if side == "before" else after_payload).update(overrides)
    before = evidence.add_source(EvidenceDraft(**before_payload))
    after = evidence.add_source(EvidenceDraft(**after_payload))

    with pytest.raises(ValueError, match="status transition"):
        build_change_vector(
            event.event_id,
            previous,
            current,
            evidence,
            signal_config(),
            previous_event_status=EventStatus.ACTIVE,
            current_event_status=EventStatus.CANCELLED,
            event_status_source_ids=(before.evidence_id, after.evidence_id),
            event=event,
        )


def test_explicit_status_transition_rejects_event_status_mismatch() -> None:
    previous = snapshot_factory("20260710000001", status=None)
    current = snapshot_factory("20260710000002", status=None)
    event = corrected_event(previous, current, status=EventStatus.ACTIVE)
    evidence = EvidenceBuilder(run_id="run-signal")
    before = evidence.add_source(EvidenceDraft(
        run_id="run-signal", corp_code=event.corp_code, event_id=event.event_id,
        submission_id=previous.submission_id, claim_code="F5_BEFORE:status",
        source_type="event_registry", source_submission_id=previous.submission_id,
        field_or_account="status", normalized_value=EventStatus.ACTIVE,
    ))
    after = evidence.add_source(EvidenceDraft(
        run_id="run-signal", corp_code=event.corp_code, event_id=event.event_id,
        submission_id=current.submission_id, claim_code="F5_AFTER:status",
        source_type="disclosure_registry", source_submission_id=current.submission_id,
        field_or_account="status", normalized_value=EventStatus.CANCELLED,
    ))

    with pytest.raises(ValueError, match="status transition"):
        build_change_vector(
            event.event_id,
            previous,
            current,
            evidence,
            signal_config(),
            previous_event_status=EventStatus.ACTIVE,
            current_event_status=EventStatus.CANCELLED,
            event_status_source_ids=(before.evidence_id, after.evidence_id),
            event=event,
        )


def test_explicit_status_transition_rejects_a_foreign_run_root() -> None:
    previous = snapshot_factory("20260710000001", status=None)
    current = snapshot_factory("20260710000002", status=None)
    event = corrected_event(previous, current, status=EventStatus.CANCELLED)
    evidence = EvidenceBuilder(run_id="run-signal")
    after = evidence.add_source(EvidenceDraft(
        run_id="run-signal", corp_code=event.corp_code, event_id=event.event_id,
        submission_id=current.submission_id, claim_code="F5_AFTER:status",
        source_type="disclosure_registry", source_submission_id=current.submission_id,
        field_or_account="status", normalized_value=EventStatus.CANCELLED,
    ))
    foreign = EvidenceBuilder(run_id="run-foreign")
    before = foreign.add_source(EvidenceDraft(
        run_id="run-foreign", corp_code=event.corp_code, event_id=event.event_id,
        submission_id=previous.submission_id, claim_code="F5_BEFORE:status",
        source_type="event_registry", source_submission_id=previous.submission_id,
        field_or_account="status", normalized_value=EventStatus.ACTIVE,
    ))

    with pytest.raises(ValueError, match="status transition"):
        build_change_vector(
            event.event_id,
            previous,
            current,
            evidence,
            signal_config(),
            previous_event_status=EventStatus.ACTIVE,
            current_event_status=EventStatus.CANCELLED,
            event_status_source_ids=(before.evidence_id, after.evidence_id),
            event=event,
        )


def test_explicit_status_transition_requires_event_aware_binding() -> None:
    previous = snapshot_factory("20260710000001", status=None)
    current = snapshot_factory("20260710000002", status=None)
    event = corrected_event(previous, current, status=EventStatus.CANCELLED)
    evidence = EvidenceBuilder(run_id="run-signal")
    before = evidence.add_source(EvidenceDraft(
        run_id="run-signal", corp_code=event.corp_code, event_id=event.event_id,
        submission_id=previous.submission_id, claim_code="F5_BEFORE:status",
        source_type="event_registry", source_submission_id=previous.submission_id,
        field_or_account="status", normalized_value=EventStatus.ACTIVE,
    ))
    after = evidence.add_source(EvidenceDraft(
        run_id="run-signal", corp_code=event.corp_code, event_id=event.event_id,
        submission_id=current.submission_id, claim_code="F5_AFTER:status",
        source_type="disclosure_registry", source_submission_id=current.submission_id,
        field_or_account="status", normalized_value=EventStatus.CANCELLED,
    ))

    with pytest.raises(ValueError, match="status transition"):
        build_change_vector(
            event.event_id,
            previous,
            current,
            evidence,
            signal_config(),
            previous_event_status=EventStatus.ACTIVE,
            current_event_status=EventStatus.CANCELLED,
            event_status_source_ids=(before.evidence_id, after.evidence_id),
        )


@pytest.mark.parametrize(
    ("path", "before", "after"),
    [
        ("maturity_date", date(2031, 7, 20), date(2031, 8, 20)),
        ("conversion_start_date", date(2027, 7, 20), date(2027, 8, 20)),
        ("conversion_end_date", date(2031, 6, 20), date(2031, 5, 20)),
        ("repayment_method", "lump_sum", "installments"),
        ("put_option", "Holder put at 100%", "Holder put at 105%"),
        ("call_option", "Issuer call at 110%", "Issuer call at 105%"),
        ("collateral.exists", False, True),
        ("collateral.amount_krw", 0, 500_000_000),
        ("collateral.collateral_type", "shares", "property"),
        ("collateral.provider", "Issuer", "Sponsor"),
        ("collateral.beneficiary", "Fund A", "Fund B"),
        ("collateral.release_condition", "maturity", "repayment"),
    ],
)
def test_named_contract_and_collateral_fields_are_material(path: str, before: object, after: object) -> None:
    previous = with_values(snapshot_factory("20260710000001"), {path: before})
    current = with_values(snapshot_factory("20260710000002"), {path: after})

    change = next(item for item in vector_for(previous, current).changes if item.field == path)

    assert change.material is True


def test_boolean_collateral_transition_uses_changed_not_numeric_direction() -> None:
    previous = with_values(
        snapshot_factory("20260710000001"), {"collateral.exists": False}
    )
    current = with_values(
        snapshot_factory("20260710000002"), {"collateral.exists": True}
    )

    change = next(
        item for item in vector_for(previous, current).changes
        if item.field == "collateral.exists"
    )

    assert change.direction == "changed"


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
        run_id="run-signal", scope=AnalysisScope.WATCHLIST, corp_name="Example Corp",
        event=event, current_snapshot=current,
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


@pytest.mark.parametrize("path", ["amount_krw", "payment_date", "use_of_proceeds.facility_krw", "maturity_date"])
def test_f5_diff_evidence_records_field_appropriate_math(path: str) -> None:
    previous = complete_purpose(snapshot_factory("20260710000001"), 500, 500)
    current = complete_purpose(snapshot_factory("20260710000002"), 600, 400)
    updates = {
        "amount_krw": 9_500_000_000,
        "payment_date": date(2026, 8, 19),
        "maturity_date": date(2031, 8, 20),
    }
    current = with_values(current, updates)
    event = corrected_event(previous, current)
    provisional = CorrectionChangeVector(
        event_id=event.event_id, from_submission_id=previous.submission_id,
        to_submission_id=current.submission_id,
    )
    context = AnalysisContext(
        run_id="run-signal", scope=AnalysisScope.WATCHLIST, corp_name="Example Corp",
        event=event, current_snapshot=current, previous_snapshot=previous,
        change_vector=provisional,
    )
    evidence = build_source_evidence_builder(context)

    vector = build_change_vector(event.event_id, previous, current, evidence, signal_config())
    change = next(item for item in vector.changes if item.field == path)
    diff = next(
        record for record in evidence.records
        if record.claim_code == "F5_DIFF" and record.field_or_account == path
    )

    assert isinstance(diff.result, dict)
    assert diff.result["material"] is change.material
    if path == "amount_krw":
        assert diff.result["absolute_change_krw"] == change.absolute_change_krw
        assert diff.result["relative_change_pct"] == str(change.relative_change_pct)
    elif path == "payment_date":
        assert diff.result["delta_days"] == change.delta_days
    elif path.startswith("use_of_proceeds"):
        assert Decimal(diff.result["share_delta_pp"]) == Decimal("10")
    elif path.endswith("_date"):
        assert diff.result["delta_days"] == change.delta_days
    else:
        assert diff.result["changed"] is True
