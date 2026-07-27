from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from signaldart.schemas import (
    AnalysisInputBundle,
    CBSubmissionSnapshot,
    ChangeDimension,
    CorrectionChangeVector,
    DimensionFlags,
    DisclosureSummary,
    EvaluationStatus,
    FieldChange,
    SignalEvaluation,
)
from tests.factories import disclosure_payload, event_factory, snapshot_factory


def test_model_rejects_unknown_raw_receipt_number() -> None:
    payload = disclosure_payload() | {"rcept_no": "must-stay-raw-only"}
    with pytest.raises(ValidationError):
        DisclosureSummary.model_validate(payload)


def test_all_models_include_schema_version() -> None:
    disclosure = DisclosureSummary.model_validate(disclosure_payload())
    assert disclosure.schema_version == "1.0"
    assert disclosure.model_dump(mode="json")["schema_version"] == "1.0"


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
        changes=[FieldChange(dimension="purpose", field="use_of_proceeds.operating_krw")],
    )
    assert vector.dimension_flags.purpose is True
    assert vector.changed_dimension_count == 1


def test_f5_original_submission_is_not_applicable() -> None:
    result = SignalEvaluation(code="F5", evaluation_status=EvaluationStatus.NOT_APPLICABLE)
    assert result.model_dump(mode="json")["evaluation_status"] == "not_applicable"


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
        )


def test_valid_json_handoff_fixture_validates() -> None:
    fixture = Path(__file__).parent / "fixtures" / "valid_analysis_input.json"
    bundle = AnalysisInputBundle.model_validate_json(fixture.read_text(encoding="utf-8"))
    assert bundle.event.latest_snapshot.submission_id == bundle.disclosure.submission_id
