from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from signaldart.schemas import (
    AnalysisInputBundle,
    CBEvent,
    CBSubmissionSnapshot,
    ChangeDimension,
    ConfidenceLevel,
    CorrectionChangeVector,
    DimensionFlags,
    DisclosureSummary,
    DocumentExtraction,
    EvidenceDraft,
    EvaluationStatus,
    EventStatus,
    FinancialLineage,
    FinancialSnapshot,
    FieldChange,
    NormalizedReportName,
    PortfolioAnalysis,
    PortfolioMetric,
    AnalysisScope,
    CorrectionKind,
    RunLog,
    RunStatus,
    SignalEvaluation,
    SourceLocation,
)
from tests.factories import disclosure_payload, event_factory, snapshot_factory


def test_model_rejects_unknown_raw_receipt_number() -> None:
    payload = disclosure_payload() | {"rcept_no": "must-stay-raw-only"}
    with pytest.raises(ValidationError):
        DisclosureSummary.model_validate(payload)


@pytest.mark.parametrize("model", [DisclosureSummary, CBSubmissionSnapshot, SignalEvaluation])
def test_public_contract_models_have_schema_version_and_strict_configuration(model: type) -> None:
    assert model.model_fields["schema_version"].default == "1.0"
    assert model.model_config["extra"] == "forbid"
    assert model.model_config["frozen"] is True
    assert model.model_config["strict"] is True


@pytest.mark.parametrize("corp_code", ["126380", "0012638A", 126380])
def test_corp_code_must_be_exactly_eight_digits(corp_code: object) -> None:
    payload = disclosure_payload() | {"corp_code": corp_code}
    with pytest.raises(ValidationError):
        DisclosureSummary.model_validate(payload)


@pytest.mark.parametrize("field", ["amount_krw", "conversion_price_krw"])
def test_cb_monetary_terms_cannot_be_negative(field: str) -> None:
    payload = snapshot_factory().model_dump() | {field: -1}
    with pytest.raises(ValidationError):
        CBSubmissionSnapshot.model_validate(payload)


def test_date_and_decimal_round_trip() -> None:
    snapshot = snapshot_factory()
    restored = CBSubmissionSnapshot.model_validate_json(snapshot.model_dump_json())
    assert restored.receipt_date == date(2026, 7, 10)
    assert restored.coupon_rate_pct == Decimal("1.25")
    assert restored == snapshot


def test_zero_null_and_presence_remain_distinct() -> None:
    snapshot = snapshot_factory()
    proceeds = snapshot.use_of_proceeds
    assert proceeds.operating_krw == 0
    assert proceeds.other_krw is None
    assert snapshot.field_presence["use_of_proceeds.other_krw"] is True


def test_absent_and_explicit_null_have_distinct_presence_round_trips() -> None:
    absent = snapshot_factory(counterparty_entity=None)
    explicit_null = snapshot_factory(
        counterparty_entity=None, field_presence_overrides={"counterparty_entity": True}
    )
    assert absent.counterparty_entity is None
    assert explicit_null.counterparty_entity is None
    assert absent.model_dump(mode="json")["field_presence"]["counterparty_entity"] is False
    assert explicit_null.model_dump(mode="json")["field_presence"]["counterparty_entity"] is True
    assert "counterparty_entity" not in absent.sources
    assert "counterparty_entity" in explicit_null.sources
    assert CBSubmissionSnapshot.model_validate_json(absent.model_dump_json()) == absent
    assert CBSubmissionSnapshot.model_validate_json(explicit_null.model_dump_json()) == explicit_null


def test_d2_presence_and_provenance_are_complete_canonical_and_version_matched() -> None:
    snapshot = snapshot_factory()
    payload = snapshot.model_dump()
    payload["field_presence"] = {"amount_krw": True}
    with pytest.raises(ValidationError):
        CBSubmissionSnapshot.model_validate(payload)
    payload = snapshot.model_dump()
    payload["sources"] = {"not.a.canonical.path": payload["sources"]["amount_krw"]}
    with pytest.raises(ValidationError):
        CBSubmissionSnapshot.model_validate(payload)
    payload = snapshot.model_dump()
    payload["sources"]["amount_krw"]["source_submission_id"] = "20260710000099"
    with pytest.raises(ValidationError):
        CBSubmissionSnapshot.model_validate(payload)


def test_strict_models_reject_coercible_python_values_but_accept_json_dates_and_decimals() -> None:
    payload = disclosure_payload() | {"is_correction": 1}
    with pytest.raises(ValidationError):
        DisclosureSummary.model_validate(payload)
    restored = CBSubmissionSnapshot.model_validate_json(snapshot_factory().model_dump_json())
    assert restored.receipt_date == date(2026, 7, 10)
    assert restored.coupon_rate_pct == Decimal("1.25")


def test_event_uses_canonical_submission_id_names() -> None:
    event = event_factory()
    payload = event.model_dump(mode="json")
    assert "original_submission_id" in payload
    assert "latest_submission_id" in payload
    assert "original_rcept_no" not in payload
    assert "latest_rcept_no" not in payload


def test_event_round_trip_keeps_snapshot_history() -> None:
    event = event_factory(correction_count=2)
    restored = type(event).model_validate_json(event.model_dump_json())
    assert restored == event
    assert len(restored.snapshot_history) == 3


def test_event_rejects_reverse_chronological_history() -> None:
    event = event_factory()
    reversed_history = event.model_dump() | {
        "submission_ids": list(reversed(event.submission_ids)),
        "original_submission_id": event.latest_submission_id,
        "latest_submission_id": event.original_submission_id,
        "latest_snapshot": event.snapshot_history[0].model_dump(),
        "snapshot_history": [snapshot.model_dump() for snapshot in reversed(event.snapshot_history)],
    }
    with pytest.raises(ValidationError):
        type(event).model_validate(reversed_history)


def test_event_rejects_duplicate_submission_id_even_with_different_receipt_date() -> None:
    event = event_factory()
    duplicate_history = event.model_dump()
    duplicate_history["snapshot_history"][1]["submission_id"] = "20260710000001"
    duplicate_history["snapshot_history"][1]["receipt_date"] = date(2026, 7, 11)
    for source in duplicate_history["snapshot_history"][1]["sources"].values():
        source["source_submission_id"] = "20260710000001"
    duplicate_history["submission_ids"] = ["20260710000001", "20260710000001"]
    duplicate_history["latest_submission_id"] = "20260710000001"
    duplicate_history["latest_snapshot"] = duplicate_history["snapshot_history"][1]
    with pytest.raises(ValidationError):
        CBEvent.model_validate(duplicate_history)


def test_change_vector_includes_detailed_changes_and_validates_flags() -> None:
    change = FieldChange(
        dimension=ChangeDimension.AMOUNT,
        field="amount_krw",
        before=10_000,
        after=20_000,
        direction="increase",
        absolute_change_krw=10_000,
        material=True,
        evidence_ids=["ev-1"],
    )
    vector = CorrectionChangeVector(
        event_id="evt-001",
        from_submission_id="20260710000001",
        to_submission_id="20260710000002",
        changes=[change],
        dimension_flags=DimensionFlags(amount=True),
        counterparty_metadata_changed=False,
        changed_dimension_count=1,
        evidence_ids=["ev-1"],
    )
    assert vector.dimension_flags.amount is True
    with pytest.raises(ValidationError):
        CorrectionChangeVector.model_validate(
            vector.model_dump() | {"dimension_flags": {"amount": False}}
        )


def test_change_vector_derives_missing_dimension_flags() -> None:
    vector = CorrectionChangeVector(
        event_id="evt-001",
        from_submission_id="20260710000001",
        to_submission_id="20260710000002",
        changes=[FieldChange(dimension=ChangeDimension.PURPOSE, field="use_of_proceeds.operating_krw")],
    )
    assert vector.dimension_flags.purpose is True
    assert vector.changed_dimension_count == 1


def test_metadata_only_counterparty_change_does_not_create_material_dimension() -> None:
    change = FieldChange(
        dimension=ChangeDimension.COUNTERPARTY,
        field="counterparty_metadata.country",
        before="KR",
        after="US",
    )
    vector = CorrectionChangeVector(
        event_id="evt-001",
        from_submission_id="20260710000001",
        to_submission_id="20260710000002",
        changes=[change],
    )
    assert vector.counterparty_metadata_changed is True
    assert vector.dimension_flags.counterparty is False
    assert vector.changed_dimension_count == 0
    with pytest.raises(ValidationError):
        CorrectionChangeVector.model_validate(
            vector.model_dump() | {"dimension_flags": {"counterparty": True}}
        )


def test_f5_original_submission_is_not_applicable() -> None:
    result = SignalEvaluation(code="F5", evaluation_status=EvaluationStatus.NOT_APPLICABLE)
    assert result.model_dump(mode="json")["evaluation_status"] == "not_applicable"


@pytest.mark.parametrize("normalized_type", ["CB_ISSUANCE_DECISION", "other"])
def test_normalized_report_type_is_a_single_canonical_literal(normalized_type: str) -> None:
    with pytest.raises(ValidationError):
        DisclosureSummary.model_validate(disclosure_payload() | {"normalized_type": normalized_type})
    with pytest.raises(ValidationError):
        NormalizedReportName(
            normalized_type=normalized_type,
            is_correction=False,
            correction_kind=CorrectionKind.NONE,
        )


def test_signal_code_is_limited_to_f1_through_f5() -> None:
    with pytest.raises(ValidationError):
        SignalEvaluation(code="F6", evaluation_status=EvaluationStatus.NOT_EVALUATED)


def test_option_terms_are_lossless_text() -> None:
    snapshot = snapshot_factory(put_option="Put at 100%", call_option="Issuer call at 110%")
    assert snapshot.put_option == "Put at 100%"
    assert snapshot.call_option == "Issuer call at 110%"


def test_snapshot_status_has_explicit_absent_or_active_presence_and_provenance() -> None:
    absent = snapshot_factory(status=None)
    assert absent.status is None
    assert absent.field_presence["status"] is False
    assert "status" not in absent.sources
    active = snapshot_factory(status=EventStatus.ACTIVE)
    assert active.field_presence["status"] is True
    assert active.sources["status"].source_submission_id == active.submission_id


def test_d2_source_requires_a_precise_locator() -> None:
    snapshot = snapshot_factory()
    payload = snapshot.model_dump()
    payload["sources"]["amount_krw"] = {
        "source_type": "dart_api", "source_submission_id": snapshot.submission_id
    }
    with pytest.raises(ValidationError):
        CBSubmissionSnapshot.model_validate(payload)


def test_analysis_input_rejects_corporation_mismatch() -> None:
    event = event_factory()
    disclosure = DisclosureSummary.model_validate(disclosure_payload())
    bad_disclosure = disclosure.model_copy(update={"corp_code": "00234567"})
    with pytest.raises(ValidationError):
        AnalysisInputBundle(
            disclosure=bad_disclosure,
            event=event,
            financial_snapshot=None,
            recent_events=[event],
            f1_history_complete=False,
        )


def test_complete_f1_history_requires_current_unique_in_window_events_and_safe_financial_data() -> None:
    event = event_factory()
    disclosure = DisclosureSummary.model_validate(disclosure_payload())
    financial = FinancialSnapshot(
        corp_code="00126380",
        as_of_filing_date=date(2026, 7, 10),
        financial_receipt_date=date(2026, 6, 30),
        financial_submission_id="20260630000001",
        business_year=2026,
        report_code="11013",
        fs_div="CFS",
        lineage=[FinancialLineage(
            concept="assets_current", amount_field="thstrm_amount", source_submission_id="20260630000001"
        )],
    )
    complete = AnalysisInputBundle(
        disclosure=disclosure,
        event=event,
        financial_snapshot=financial,
        recent_events=[event],
        f1_history_complete=True,
    )
    assert complete.f1_history_complete is True
    with pytest.raises(ValidationError):
        AnalysisInputBundle(
            disclosure=disclosure,
            event=event,
            financial_snapshot=financial.model_copy(update={"as_of_filing_date": date(2026, 7, 11)}),
            recent_events=[event],
            f1_history_complete=True,
        )
    with pytest.raises(ValidationError):
        AnalysisInputBundle(
            disclosure=disclosure,
            event=event,
            financial_snapshot=None,
            recent_events=[],
            f1_history_complete=True,
        )


def test_complete_f1_history_uses_original_receipt_and_inclusive_364_day_window() -> None:
    as_of_date = date(2026, 7, 10)
    current = event_factory(event_id="evt-current", receipt_date=as_of_date)
    disclosure = DisclosureSummary.model_validate(disclosure_payload())
    boundary_event = event_factory(
        correction_count=0,
        event_id="evt-boundary",
        receipt_date=as_of_date - timedelta(days=364),
    )
    AnalysisInputBundle(
        disclosure=disclosure,
        event=current,
        recent_events=[current, boundary_event],
        f1_history_complete=True,
    )
    too_old = event_factory(
        correction_count=0,
        event_id="evt-too-old",
        receipt_date=as_of_date - timedelta(days=365),
    )
    with pytest.raises(ValidationError):
        AnalysisInputBundle(
            disclosure=disclosure,
            event=current,
            recent_events=[current, too_old],
            f1_history_complete=True,
        )


def test_complete_f1_history_rejects_old_original_with_recent_correction() -> None:
    as_of_date = date(2026, 7, 10)
    current = event_factory(event_id="evt-current", receipt_date=as_of_date)
    old = snapshot_factory("20250709000001", receipt_date=as_of_date - timedelta(days=365))
    correction = snapshot_factory("20260710000003", receipt_date=as_of_date)
    corrected_event = CBEvent(
        event_id="evt-old-original",
        corp_code="00126380",
        original_submission_id=old.submission_id,
        latest_submission_id=correction.submission_id,
        submission_ids=[old.submission_id, correction.submission_id],
        correction_count=1,
        status=EventStatus.ACTIVE,
        latest_snapshot=correction,
        snapshot_history=[old, correction],
    )
    with pytest.raises(ValidationError):
        AnalysisInputBundle(
            disclosure=DisclosureSummary.model_validate(disclosure_payload()),
            event=current,
            recent_events=[current, corrected_event],
            f1_history_complete=True,
        )


def test_financial_receipt_cannot_be_after_as_of_date() -> None:
    with pytest.raises(ValidationError):
        FinancialSnapshot(
            corp_code="00126380",
            as_of_filing_date=date(2026, 7, 10),
            financial_receipt_date=date(2026, 7, 11),
            financial_submission_id="20260630000001",
            business_year=2026,
            report_code="11013",
            fs_div="CFS",
        )


def test_financial_facts_require_exact_matching_lineage() -> None:
    base = {
        "corp_code": "00126380",
        "as_of_filing_date": date(2026, 7, 10),
        "financial_receipt_date": date(2026, 6, 30),
        "financial_submission_id": "20260630000001",
        "business_year": 2026,
        "report_code": "11013",
        "fs_div": "CFS",
        "assets_current": 100,
    }
    with pytest.raises(ValidationError):
        FinancialSnapshot(**base)
    mismatched = FinancialLineage(
        concept="assets_current", amount_field="thstrm_amount", normalized_value=99,
        source_submission_id="20260630000001",
    )
    with pytest.raises(ValidationError):
        FinancialSnapshot(**base, lineage=[mismatched])
    matching = FinancialLineage(
        concept="assets_current", amount_field="thstrm_amount", normalized_value=100,
        source_submission_id="20260630000001",
    )
    with pytest.raises(ValidationError):
        FinancialSnapshot(
            **base,
            lineage=[matching.model_copy(update={"source_submission_id": "20260630000002"})],
        )
    with pytest.raises(ValidationError):
        FinancialSnapshot(**base, lineage=[matching, matching])
    assert FinancialSnapshot(**base, lineage=[matching]).assets_current == 100


def test_run_log_runtime_mode_and_output_flags_serialize() -> None:
    run_log = RunLog(
        run_id="run-1",
        mode="replay",
        case_id="case-1",
        stage="stage-1",
        started_at=datetime(2026, 7, 10, tzinfo=timezone.utc),
        run_status=RunStatus.SUCCESS,
        portfolio_metrics_generated=True,
        analysis_findings_generated=False,
    )
    assert run_log.model_dump(mode="json")["mode"] == "replay"
    assert run_log.model_dump(mode="json")["portfolio_metrics_generated"] is True
    assert run_log.model_dump(mode="json")["analysis_findings_generated"] is False


def test_confidence_levels_and_portfolio_fields_serialize() -> None:
    extraction = DocumentExtraction(submission_id="20260710000002", extraction_confidence=ConfidenceLevel.HIGH)
    draft = EvidenceDraft(run_id="run-1", claim_code="F5", source_type="dart", confidence=ConfidenceLevel.MEDIUM)
    metric = PortfolioMetric(run_id="run-1", scope=AnalysisScope.PILOT, metric_code="m", dimension="amount", notes="note")
    portfolio = PortfolioAnalysis(
        run_id="run-1", scope=AnalysisScope.PILOT, company_count=1,
        query_start_date=date(2026, 1, 1), query_end_date=date(2026, 7, 10),
        correction_submission_count=2, compound_change_event_count=1, metrics=[metric],
    )
    assert extraction.model_dump(mode="json")["extraction_confidence"] == "high"
    assert draft.model_dump(mode="json")["confidence"] == "medium"
    payload = portfolio.model_dump(mode="json")
    assert payload["correction_submission_count"] == 2
    assert payload["compound_change_event_count"] == 1
    assert payload["metrics"][0]["dimension"] == "amount"
    assert payload["metrics"][0]["notes"] == "note"


def test_valid_json_handoff_fixture_validates() -> None:
    fixture = Path(__file__).parent / "fixtures" / "valid_analysis_input.json"
    bundle = AnalysisInputBundle.model_validate_json(fixture.read_text(encoding="utf-8"))
    assert bundle.event.latest_snapshot.submission_id == bundle.disclosure.submission_id
    assert bundle.f1_history_complete is True
    assert {event.event_id for event in bundle.recent_events} == {"evt-001", "evt-prior-001"}
    assert bundle.financial_snapshot is not None
    assert bundle.financial_snapshot.lineage
    assert bundle.event.latest_snapshot.sources["amount_krw"].source_submission_id == "20260710000002"
