from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from signaldart.event_registry import match_or_create_event
from signaldart.schemas import (
    AnalysisContext,
    AnalysisInputBundle,
    AnalysisResult,
    AnalysisScope,
    CBEvent,
    CBSubmissionSnapshot,
    ChangeDimension,
    ConfidenceLevel,
    CorrectionChangeVector,
    CorrectionKind,
    DataQuality,
    DimensionFlags,
    DisclosureSummary,
    DocumentExtraction,
    DocumentOriginalReference,
    DocumentSnapshotField,
    EvidenceDraft,
    EvidenceRecord,
    EvaluationStatus,
    EventStatus,
    EventRegistry,
    FinancialLineage,
    FinancialSnapshot,
    FieldChange,
    NormalizedReportName,
    PortfolioAnalysis,
    PortfolioMetric,
    ReplayBundle,
    ReplayManifest,
    ReplayRuntimeArtifact,
    ReplayStage,
    ReviewPriority,
    RunLog,
    RunStatus,
    SignalEvaluation,
    SourceLocation,
    WarningCode,
)
from tests.factories import disclosure_payload, event_factory, snapshot_factory


_REPLAY_FINANCIAL_PATH = "financial_rows/20260630000001-CFS.json"
_REPLAY_FINANCIAL_BYTES = b'{"list":[]}'
_REPLAY_FINANCIAL_SHA256 = (
    "6d355a642ffed28c2afbda550638c33deb10c7f463ea5f2ce79a5ee5a8e15a4c"
)


def _financial_lineage_payload(
    concept: str,
    normalized_value: int,
    *,
    report_code: str = "11013",
    fs_div: str = "CFS",
    currency: str = "KRW",
    amount_field: str | None = None,
    period_start_date: date | None = None,
    period_end_date: date | None = None,
) -> dict[str, object]:
    prior = concept.endswith("_prior") or "_prior_" in concept
    cumulative = concept.startswith("operating_cash_flow_")
    report_end_month_day = {
        "11013": (3, 31),
        "11012": (6, 30),
        "11014": (9, 30),
        "11011": (12, 31),
    }[report_code]
    if period_start_date is None and cumulative:
        period_start_date = date(2025 if prior else 2026, 1, 1)
    if period_end_date is None:
        end_month_day = (12, 31) if prior and not cumulative else report_end_month_day
        period_end_date = date(
            2025 if prior else 2026,
            end_month_day[0],
            end_month_day[1],
        )
    if amount_field is None:
        if cumulative:
            amount_field = "frmtrm_q_amount" if prior and report_code != "11011" else (
                "frmtrm_amount" if prior else "thstrm_amount"
            )
        else:
            amount_field = "frmtrm_amount" if prior else "thstrm_amount"
    return {
        "concept": concept,
        "account_id": f"ifrs-full_{concept}",
        "account_nm": concept,
        "amount_field": amount_field,
        "raw_value": str(normalized_value),
        "normalized_value": normalized_value,
        "currency": currency,
        "source_submission_id": "20260630000001",
        "source_location": {
            "source_type": "financial_api",
            "source_submission_id": "20260630000001",
            "source_path": f"rows.{concept}",
        },
        "report_code": report_code,
        "fs_div": fs_div,
        "period_role": "prior" if prior else "current",
        "period_type": "cumulative" if cumulative else "instant",
        "period_start_date": period_start_date,
        "period_end_date": period_end_date,
    }


def _financial_snapshot_payload() -> dict[str, object]:
    return {
        "corp_code": "00126380",
        "as_of_filing_date": date(2026, 7, 10),
        "financial_receipt_date": date(2026, 6, 30),
        "financial_submission_id": "20260630000001",
        "business_year": 2026,
        "report_code": "11013",
        "fs_div": "CFS",
        "currency": "KRW",
        "assets_current": 100,
        "operating_cash_flow_current_cumulative": -20,
        "operating_cash_flow_prior_cumulative": -10,
        "lineage": [
            _financial_lineage_payload("assets_current", 100),
            _financial_lineage_payload("operating_cash_flow_current_cumulative", -20),
            _financial_lineage_payload("operating_cash_flow_prior_cumulative", -10),
        ],
    }


def _analysis_result_payload(
    *,
    correction_count: int,
    signals: list[SignalEvaluation],
) -> dict[str, object]:
    return {
        "event_id": "evt-001",
        "scope": AnalysisScope.WATCHLIST,
        "corp_code": "00126380",
        "corp_name": "Example Corp",
        "latest_submission_id": "20260710000002",
        "filing_date": date(2026, 7, 10),
        "review_priority": ReviewPriority.INFO,
        "data_quality": DataQuality.COMPLETE,
        "signals": signals,
        "correction_count": correction_count,
    }


def _valid_replay_payload() -> dict[str, object]:
    stage = {
        "name": "T2",
        "as_of_datetime": datetime(2026, 7, 10, 18, 0, tzinfo=timezone.utc),
        "visible_submission_ids": ["20260710000001", "20260710000002"],
    }
    manifest = {
        "case_id": "correction_demo",
        "timezone": "Asia/Seoul",
        "scope": AnalysisScope.WATCHLIST,
        "watchlist_path": "config/watchlist.csv",
        "stages": [
            {
                "name": "T1",
                "as_of_datetime": datetime(2026, 7, 1, 18, 0, tzinfo=timezone.utc),
                "visible_submission_ids": ["20260710000001"],
            },
            dict(stage),
        ],
        "files": [
            {
                "path": _REPLAY_FINANCIAL_PATH,
                "sha256": _REPLAY_FINANCIAL_SHA256,
            }
        ],
    }
    original_disclosure = disclosure_payload() | {
        "submission_id": "20260710000001",
        "receipt_date": date(2026, 7, 1),
        "raw_report_name": "전환사채권발행결정",
        "is_correction": False,
        "correction_kind": CorrectionKind.NONE,
    }
    current_disclosure = disclosure_payload()
    original_snapshot = snapshot_factory(
        "20260710000001", receipt_date=date(2026, 7, 1)
    )
    current_snapshot = snapshot_factory()
    return {
        "case_id": "correction_demo",
        "scope": AnalysisScope.WATCHLIST,
        "manifest": manifest,
        "stage": stage,
        "disclosures": [
            DisclosureSummary.model_validate(original_disclosure).model_dump(),
            DisclosureSummary.model_validate(current_disclosure).model_dump(),
        ],
        "cb_records": [
            original_snapshot.model_dump(),
            current_snapshot.model_dump(),
        ],
        "financial_candidates": [
            {
                "corp_code": "00126380",
                "receipt_date": date(2026, 6, 30),
                "financial_submission_id": "20260630000001",
                "business_year": 2026,
                "report_code": "11013",
                "fs_div": "CFS",
                "raw_rows_path": _REPLAY_FINANCIAL_PATH,
            }
        ],
        "history_events": [event_factory().model_dump()],
        "documents_dir": "documents",
        "ai_cache_dir": "ai_cache",
        "runtime_artifacts": (
            {
                "relative_path": _REPLAY_FINANCIAL_PATH,
                "sha256": _REPLAY_FINANCIAL_SHA256,
                "data": _REPLAY_FINANCIAL_BYTES,
                "role": "financial_row",
                "namespace": None,
            },
        ),
    }


def test_model_rejects_unknown_raw_receipt_number() -> None:
    payload = disclosure_payload() | {"rcept_no": "must-stay-raw-only"}
    with pytest.raises(ValidationError):
        DisclosureSummary.model_validate(payload)


@pytest.mark.parametrize(
    "model",
    [
        DisclosureSummary,
        CBSubmissionSnapshot,
        SignalEvaluation,
        ReplayRuntimeArtifact,
    ],
)
def test_public_contract_models_have_schema_version_and_strict_configuration(
    model: type,
) -> None:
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
    assert (
        absent.model_dump(mode="json")["field_presence"]["counterparty_entity"] is False
    )
    assert (
        explicit_null.model_dump(mode="json")["field_presence"]["counterparty_entity"]
        is True
    )
    assert "counterparty_entity" not in absent.sources
    assert "counterparty_entity" in explicit_null.sources
    assert CBSubmissionSnapshot.model_validate_json(absent.model_dump_json()) == absent
    assert (
        CBSubmissionSnapshot.model_validate_json(explicit_null.model_dump_json())
        == explicit_null
    )


def test_d2_presence_and_provenance_are_complete_canonical_and_version_matched() -> (
    None
):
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


def test_strict_models_reject_coercible_python_values_but_accept_json_dates_and_decimals() -> (
    None
):
    payload = disclosure_payload() | {"is_correction": 1}
    with pytest.raises(ValidationError):
        DisclosureSummary.model_validate(payload)
    restored = CBSubmissionSnapshot.model_validate_json(
        snapshot_factory().model_dump_json()
    )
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
        "snapshot_history": [
            snapshot.model_dump() for snapshot in reversed(event.snapshot_history)
        ],
    }
    with pytest.raises(ValidationError):
        type(event).model_validate(reversed_history)


def test_event_rejects_duplicate_submission_id_even_with_different_receipt_date() -> (
    None
):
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
        changes=[
            FieldChange(
                dimension=ChangeDimension.PURPOSE,
                field="use_of_proceeds.operating_krw",
                before=0,
                after=1,
                direction="increase",
            )
        ],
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
    result = SignalEvaluation(
        code="F5", evaluation_status=EvaluationStatus.NOT_APPLICABLE
    )
    assert result.model_dump(mode="json")["evaluation_status"] == "not_applicable"


@pytest.mark.parametrize("normalized_type", ["CB_ISSUANCE_DECISION", "other"])
def test_normalized_report_type_is_a_single_canonical_literal(
    normalized_type: str,
) -> None:
    with pytest.raises(ValidationError):
        DisclosureSummary.model_validate(
            disclosure_payload() | {"normalized_type": normalized_type}
        )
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
    snapshot = snapshot_factory(
        put_option="Put at 100%", call_option="Issuer call at 110%"
    )
    assert snapshot.put_option == "Put at 100%"
    assert snapshot.call_option == "Issuer call at 110%"


def test_snapshot_status_has_explicit_absent_or_active_presence_and_provenance() -> (
    None
):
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
        "source_type": "dart_api",
        "source_submission_id": snapshot.submission_id,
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


def test_complete_f1_history_requires_current_unique_in_window_events_and_safe_financial_data() -> (
    None
):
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
        currency="KRW",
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
            financial_snapshot=financial.model_copy(
                update={"as_of_filing_date": date(2026, 7, 11)}
            ),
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


def test_complete_f1_history_uses_original_receipt_and_inclusive_364_day_window() -> (
    None
):
    as_of_date = date(2026, 7, 10)
    current = event_factory(event_id="evt-current", receipt_date=as_of_date)
    disclosure = DisclosureSummary.model_validate(disclosure_payload())
    boundary_event = event_factory(
        correction_count=0,
        event_id="evt-boundary",
        receipt_date=as_of_date - timedelta(days=364),
        submission_prefix="202507110000",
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
        submission_prefix="202507100000",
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
    old = snapshot_factory(
        "20250709000001", receipt_date=as_of_date - timedelta(days=365)
    )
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
    base = _financial_snapshot_payload()
    assets_lineage = base["lineage"][0]
    base["lineage"] = base["lineage"][1:]
    with pytest.raises(ValidationError):
        FinancialSnapshot.model_validate(base)
    base = _financial_snapshot_payload()
    base["lineage"][0]["normalized_value"] = 99
    with pytest.raises(ValidationError):
        FinancialSnapshot.model_validate(base)
    base = _financial_snapshot_payload()
    base["lineage"][0]["source_submission_id"] = "20260630000002"
    with pytest.raises(ValidationError):
        FinancialSnapshot.model_validate(base)
    base = _financial_snapshot_payload()
    base["lineage"].append(dict(assets_lineage))
    with pytest.raises(ValidationError):
        FinancialSnapshot.model_validate(base)
    assert (
        FinancialSnapshot.model_validate(_financial_snapshot_payload()).assets_current
        == 100
    )


# Requirements: ORIGINAL:10,15 · DESIGN:6.10,9
def test_analysis_input_binds_disclosure_date_to_latest_snapshot_before_financial_cutoff() -> (
    None
):
    event = event_factory(receipt_date=date(2026, 7, 10))
    disclosure = DisclosureSummary.model_validate(
        disclosure_payload() | {"receipt_date": date(2026, 7, 20)}
    )
    financial = FinancialSnapshot(
        corp_code="00126380",
        as_of_filing_date=date(2026, 7, 20),
        financial_receipt_date=date(2026, 7, 15),
        financial_submission_id="20260715000001",
        business_year=2026,
        report_code="11013",
        fs_div="CFS",
    )
    with pytest.raises(ValidationError):
        AnalysisInputBundle(
            disclosure=disclosure,
            event=event,
            financial_snapshot=financial,
            recent_events=[event],
            f1_history_complete=False,
        )


# Requirements: ORIGINAL:13,18 · DESIGN:6.3,6.10,10
def test_structured_document_conflict_is_quarantined_without_adopted_value() -> None:
    snapshot = snapshot_factory()
    payload = snapshot.model_dump()
    payload["amount_krw"] = None
    payload["sources"].pop("amount_krw")
    payload["conflicts"] = [
        {
            "field_path": "amount_krw",
            "structured_candidate": {
                "value": 10_000_000_000,
                "source": {
                    "source_type": "cb_api",
                    "source_submission_id": snapshot.submission_id,
                    "source_path": "cb.amount_krw",
                },
            },
            "document_candidate": {
                "value": 9_000_000_000,
                "source": {
                    "source_type": "document",
                    "source_submission_id": snapshot.submission_id,
                    "page": 3,
                    "section": "정정사항",
                },
            },
            "status": "unresolved",
        }
    ]
    payload["warning_codes"] = [WarningCode.STRUCTURED_DOCUMENT_CONFLICT]
    restored = CBSubmissionSnapshot.model_validate(payload)
    assert restored.amount_krw is None
    assert "amount_krw" not in restored.sources
    assert restored.model_dump(mode="json")["conflicts"][0]["status"] == "unresolved"


# Requirements: ORIGINAL:13 · DESIGN:6.3,6.10
def test_unresolved_status_conflict_crosses_event_and_analysis_handoff() -> None:
    prior = snapshot_factory("20260701000001", receipt_date=date(2026, 7, 1))
    payload = snapshot_factory().model_dump()
    payload["status"] = None
    payload["sources"].pop("status")
    payload["conflicts"] = [
        {
            "field_path": "status",
            "structured_candidate": {
                "value": EventStatus.ACTIVE,
                "source": {
                    "source_type": "cb_api",
                    "source_submission_id": "20260710000002",
                    "source_path": "cb.status",
                },
            },
            "document_candidate": {
                "value": EventStatus.WITHDRAWN,
                "source": {
                    "source_type": "document",
                    "source_submission_id": "20260710000002",
                    "page": 3,
                    "section": "정정사항",
                },
            },
            "status": "unresolved",
        }
    ]
    payload["warning_codes"] = [WarningCode.STRUCTURED_DOCUMENT_CONFLICT]
    conflicted_latest = CBSubmissionSnapshot.model_validate(payload)
    event = CBEvent(
        event_id="evt-status-conflict",
        corp_code="00126380",
        original_submission_id=prior.submission_id,
        latest_submission_id=conflicted_latest.submission_id,
        submission_ids=[prior.submission_id, conflicted_latest.submission_id],
        correction_count=1,
        status=EventStatus.ACTIVE,
        latest_snapshot=conflicted_latest,
        snapshot_history=[prior, conflicted_latest],
    )

    bundle = AnalysisInputBundle(
        disclosure=DisclosureSummary.model_validate(disclosure_payload()),
        event=event,
        recent_events=[event],
        f1_history_complete=False,
    )

    assert bundle.event.status is EventStatus.ACTIVE
    assert bundle.event.latest_snapshot.status is None
    assert "status" not in bundle.event.latest_snapshot.sources
    assert bundle.event.latest_snapshot.warning_codes == [
        WarningCode.STRUCTURED_DOCUMENT_CONFLICT
    ]


@pytest.mark.parametrize(
    "mutation",
    [
        "equal_candidates",
        "wrong_submission",
        "adopted_value",
        "missing_warning",
        "warning_without_conflict",
    ],
)
def test_structured_document_conflict_invariants_reject_contradictions(
    mutation: str,
) -> None:
    snapshot = snapshot_factory()
    payload = snapshot.model_dump()
    payload["amount_krw"] = None
    payload["sources"].pop("amount_krw")
    conflict = {
        "field_path": "amount_krw",
        "structured_candidate": {
            "value": 10_000_000_000,
            "source": {
                "source_type": "cb_api",
                "source_submission_id": snapshot.submission_id,
                "source_path": "cb.amount_krw",
            },
        },
        "document_candidate": {
            "value": 9_000_000_000,
            "source": {
                "source_type": "document",
                "source_submission_id": snapshot.submission_id,
                "page": 3,
            },
        },
        "status": "unresolved",
    }
    payload["conflicts"] = [conflict]
    payload["warning_codes"] = [WarningCode.STRUCTURED_DOCUMENT_CONFLICT]
    if mutation == "equal_candidates":
        conflict["document_candidate"]["value"] = 10_000_000_000
    elif mutation == "wrong_submission":
        conflict["document_candidate"]["source"]["source_submission_id"] = (
            "20260710000099"
        )
    elif mutation == "adopted_value":
        payload["amount_krw"] = 10_000_000_000
    elif mutation == "missing_warning":
        payload["warning_codes"] = []
    else:
        payload = snapshot.model_dump()
        payload["conflicts"] = []
        payload["warning_codes"] = [WarningCode.STRUCTURED_DOCUMENT_CONFLICT]
    with pytest.raises(ValidationError):
        CBSubmissionSnapshot.model_validate(payload)


# Requirements: ORIGINAL:15 · DESIGN:6.4,9
def test_financial_lineage_carries_report_period_currency_and_source_location() -> None:
    snapshot = FinancialSnapshot.model_validate(_financial_snapshot_payload())
    restored = FinancialSnapshot.model_validate_json(snapshot.model_dump_json())
    assert restored == snapshot
    assert snapshot.lineage[1].period_type == "cumulative"
    assert snapshot.lineage[1].source_location.source_path


def test_financial_lineage_rejects_wrong_interim_ocf_amount_field() -> None:
    payload = _financial_snapshot_payload()
    payload["lineage"][1]["amount_field"] = "frmtrm_amount"
    with pytest.raises(ValidationError):
        FinancialSnapshot.model_validate(payload)


def test_financial_lineage_rejects_mismatched_ocf_period_boundaries() -> None:
    payload = _financial_snapshot_payload()
    payload["lineage"][2]["period_end_date"] = date(2025, 7, 31)
    with pytest.raises(ValidationError):
        FinancialSnapshot.model_validate(payload)
    payload = _financial_snapshot_payload()
    payload["lineage"][2]["period_start_date"] = date(2024, 1, 1)
    with pytest.raises(ValidationError):
        FinancialSnapshot.model_validate(payload)


@pytest.mark.parametrize(
    ("report_code", "valid_end", "invalid_end", "amount_field"),
    [
        ("11013", date(2026, 3, 31), date(2026, 6, 30), "thstrm_amount"),
        ("11012", date(2026, 6, 30), date(2026, 3, 31), "thstrm_amount"),
        ("11014", date(2026, 9, 30), date(2026, 6, 30), "thstrm_amount"),
        ("11011", date(2026, 12, 31), date(2026, 9, 30), "thstrm_amount"),
    ],
)
def test_financial_lineage_period_duration_matches_report_code(
    report_code: str,
    valid_end: date,
    invalid_end: date,
    amount_field: str,
) -> None:
    payload = _financial_lineage_payload(
        "operating_cash_flow_current_cumulative",
        -20,
        report_code=report_code,
        amount_field=amount_field,
        period_end_date=valid_end,
    )
    assert FinancialLineage.model_validate(payload).period_end_date == valid_end
    payload["period_end_date"] = invalid_end
    with pytest.raises(ValidationError):
        FinancialLineage.model_validate(payload)


@pytest.mark.parametrize(
    ("report_code", "expected_month_day", "wrong_month_day"),
    [
        ("11013", (3, 31), (6, 30)),
        ("11012", (6, 30), (3, 31)),
        ("11014", (9, 30), (6, 30)),
        ("11011", (12, 31), (9, 30)),
    ],
)
def test_instant_lineage_uses_report_end_for_current_and_year_end_for_prior_balance(
    report_code: str,
    expected_month_day: tuple[int, int],
    wrong_month_day: tuple[int, int],
) -> None:
    payload = _financial_snapshot_payload()
    payload["report_code"] = report_code
    payload["financial_receipt_date"] = date(2027, 1, 1)
    payload["as_of_filing_date"] = date(2027, 1, 1)
    payload["lineage"].append(
        _financial_lineage_payload("liabilities_prior", 50, report_code=report_code)
    )
    payload["liabilities_prior"] = 50
    for lineage in payload["lineage"]:
        lineage["report_code"] = report_code
        year = 2025 if lineage["period_role"] == "prior" else 2026
        lineage["period_end_date"] = date(
            year,
            *(
                (12, 31)
                if lineage["period_role"] == "prior"
                and lineage["period_type"] == "instant"
                else expected_month_day
            ),
        )
        if lineage["concept"].startswith("operating_cash_flow_"):
            if report_code == "11011":
                lineage["amount_field"] = (
                    "frmtrm_amount"
                    if lineage["period_role"] == "prior"
                    else "thstrm_amount"
                )

    assert FinancialSnapshot.model_validate(payload).lineage[0].period_end_date == date(
        2026, *expected_month_day
    )

    payload["lineage"][0]["period_end_date"] = date(2026, *wrong_month_day)
    with pytest.raises(ValidationError):
        FinancialSnapshot.model_validate(payload)

    payload["lineage"][0]["period_end_date"] = date(2026, *expected_month_day)
    invalid_prior_month_day = (
        wrong_month_day if report_code == "11011" else expected_month_day
    )
    payload["lineage"][-1]["period_end_date"] = date(2025, *invalid_prior_month_day)
    with pytest.raises(ValidationError):
        FinancialSnapshot.model_validate(payload)


@pytest.mark.parametrize("future_lineage_type", ["instant", "cumulative"])
def test_financial_lineage_period_end_cannot_follow_financial_receipt_date(
    future_lineage_type: str,
) -> None:
    payload = _financial_snapshot_payload()
    payload["financial_receipt_date"] = date(2026, 3, 31)
    if future_lineage_type == "instant":
        payload["lineage"][0]["period_end_date"] = date(2026, 4, 1)
    else:
        payload["lineage"][1]["period_start_date"] = date(2026, 4, 1)
        payload["lineage"][1]["period_end_date"] = date(2026, 6, 30)
        payload["lineage"][2]["period_start_date"] = date(2025, 4, 1)
        payload["lineage"][2]["period_end_date"] = date(2025, 6, 30)

    with pytest.raises(ValidationError):
        FinancialSnapshot.model_validate(payload)


@pytest.mark.parametrize(
    ("target", "value"),
    [
        ("snapshot_fs_div", "CONSOLIDATED"),
        ("snapshot_report_code", "11099"),
        ("lineage_fs_div", "OFS"),
        ("lineage_report_code", "11012"),
        ("lineage_currency", "USD"),
        ("missing_location", None),
    ],
)
def test_financial_lineage_rejects_division_report_currency_and_location_conflicts(
    target: str, value: str | None
) -> None:
    payload = _financial_snapshot_payload()
    if target == "snapshot_fs_div":
        payload["fs_div"] = value
    elif target == "snapshot_report_code":
        payload["report_code"] = value
    elif target == "lineage_fs_div":
        payload["lineage"][0]["fs_div"] = value
    elif target == "lineage_report_code":
        payload["lineage"][0]["report_code"] = value
    elif target == "lineage_currency":
        payload["lineage"][0]["currency"] = value
    else:
        payload["lineage"][0].pop("source_location")
    with pytest.raises(ValidationError):
        FinancialSnapshot.model_validate(payload)


def test_annual_ocf_uses_non_additive_amount_fields() -> None:
    payload = _financial_snapshot_payload()
    payload["report_code"] = "11011"
    payload["financial_receipt_date"] = date(2027, 1, 1)
    payload["as_of_filing_date"] = date(2027, 1, 1)
    for lineage in payload["lineage"]:
        lineage["report_code"] = "11011"
        lineage["period_end_date"] = date(
            2025 if lineage["period_role"] == "prior" else 2026,
            12,
            31,
        )
    payload["lineage"][1]["amount_field"] = "thstrm_amount"
    payload["lineage"][2]["amount_field"] = "frmtrm_amount"
    assert FinancialSnapshot.model_validate(payload).report_code == "11011"


@pytest.mark.parametrize(
    "payload",
    [
        {"source_type": "document", "source_path": "   "},
        {"source_type": "document", "section": "\t\r\n"},
    ],
)
def test_source_location_rejects_whitespace_only_locator(
    payload: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        SourceLocation.model_validate(payload)


# Requirements: ORIGINAL:14,16,19.12 · DESIGN:6.5,6.6,6.9
@pytest.mark.parametrize(
    ("field", "dimension"),
    [
        ("status", ChangeDimension.AMOUNT),
        ("repayment_method", ChangeDimension.PURPOSE),
        ("payment_date", ChangeDimension.MATURITY_AND_OPTIONS),
        ("not.a.canonical.path", ChangeDimension.AMOUNT),
        ("bond_round", ChangeDimension.MATURITY_AND_OPTIONS),
    ],
)
def test_field_change_rejects_noncanonical_or_mislabelled_paths(
    field: str, dimension: ChangeDimension
) -> None:
    with pytest.raises(ValidationError):
        FieldChange(
            dimension=dimension,
            field=field,
            before="old",
            after="new",
            direction="changed",
        )


def test_field_change_rejects_unchanged_values_and_wrong_obvious_directions() -> None:
    with pytest.raises(ValidationError):
        FieldChange(
            dimension=ChangeDimension.AMOUNT,
            field="amount_krw",
            before=100,
            after=100,
            direction="changed",
        )
    with pytest.raises(ValidationError):
        FieldChange(
            dimension=ChangeDimension.AMOUNT,
            field="amount_krw",
            before=100,
            after=200,
            direction="decrease",
        )
    with pytest.raises(ValidationError):
        FieldChange(
            dimension=ChangeDimension.SCHEDULE,
            field="payment_date",
            before=date(2026, 7, 1),
            after=date(2026, 8, 1),
            direction="advanced",
            delta_days=31,
        )
    with pytest.raises(ValidationError):
        FieldChange.model_validate_json(
            json.dumps(
                {
                    "dimension": "schedule",
                    "field": "payment_date",
                    "before": "2026-07-01",
                    "after": "2026-08-01",
                    "direction": "advanced",
                    "delta_days": 31,
                }
            )
        )
    with pytest.raises(ValidationError):
        FieldChange.model_validate_json(
            json.dumps(
                {
                    "dimension": "maturity_and_options",
                    "field": "coupon_rate_pct",
                    "before": "1.25",
                    "after": "2.00",
                    "direction": "decrease",
                }
            )
        )


@pytest.mark.parametrize(
    ("dimension", "field", "before", "after", "direction"),
    [
        (ChangeDimension.SCHEDULE, "payment_date", None, "2026-07-01", "delayed"),
        (
            ChangeDimension.SCHEDULE,
            "payment_date",
            "2026-07-01",
            None,
            "advanced",
        ),
        (ChangeDimension.AMOUNT, "amount_krw", None, 100, "increase"),
        (ChangeDimension.AMOUNT, "amount_krw", 100, None, "decrease"),
    ],
)
def test_field_change_rejects_wrong_one_sided_date_or_numeric_direction(
    dimension: ChangeDimension,
    field: str,
    before: object,
    after: object,
    direction: str,
) -> None:
    with pytest.raises(ValidationError):
        FieldChange(
            dimension=dimension,
            field=field,
            before=before,
            after=after,
            direction=direction,
        )


def test_analysis_context_binds_latest_previous_and_vector_versions() -> None:
    event = event_factory(correction_count=2)
    skipped_previous = event.snapshot_history[0]
    vector = CorrectionChangeVector(
        event_id=event.event_id,
        from_submission_id=skipped_previous.submission_id,
        to_submission_id=event.latest_submission_id,
    )
    with pytest.raises(ValidationError):
        AnalysisContext(
            run_id="run-a",
            scope=AnalysisScope.WATCHLIST,
            corp_name="Example Corp",
            event=event,
            current_snapshot=event.latest_snapshot,
            previous_snapshot=skipped_previous,
            change_vector=vector,
        )
    with pytest.raises(ValidationError):
        AnalysisContext(
            run_id="run-a",
            scope=AnalysisScope.WATCHLIST,
            corp_name="Example Corp",
            event=event,
            current_snapshot=event.latest_snapshot,
            previous_snapshot=event.snapshot_history[-2],
            change_vector=vector.model_copy(update={"event_id": "evt-other"}),
        )


def test_analysis_context_for_original_forbids_previous_snapshot_and_vector() -> None:
    event = event_factory(correction_count=0)
    with pytest.raises(ValidationError):
        AnalysisContext(
            run_id="run-a",
            scope=AnalysisScope.WATCHLIST,
            corp_name="Example Corp",
            event=event,
            current_snapshot=event.latest_snapshot,
            previous_snapshot=event.latest_snapshot,
            change_vector=CorrectionChangeVector(
                event_id=event.event_id,
                from_submission_id=event.latest_submission_id,
                to_submission_id=event.latest_submission_id,
            ),
        )


def test_analysis_context_rejects_financial_snapshot_from_another_company() -> None:
    event = event_factory(correction_count=0)
    financial = FinancialSnapshot.model_validate(
        _financial_snapshot_payload()
    ).model_copy(
        update={
            "corp_code": "00999999",
            "as_of_filing_date": event.latest_snapshot.receipt_date,
        }
    )

    with pytest.raises(ValidationError, match="financial_snapshot corp_code"):
        AnalysisContext(
            run_id="run-a",
            scope=AnalysisScope.WATCHLIST,
            corp_name="Example Corp",
            event=event,
            current_snapshot=event.latest_snapshot,
            financial_snapshot=financial,
        )


# Requirements: ORIGINAL:13,14,16 · DESIGN:6.2,6.9
@pytest.mark.parametrize(
    ("is_correction", "correction_kind"),
    [
        (False, CorrectionKind.WITHDRAWAL),
        (True, CorrectionKind.NONE),
    ],
)
def test_report_name_correction_flag_and_kind_are_bijective(
    is_correction: bool, correction_kind: CorrectionKind
) -> None:
    with pytest.raises(ValidationError):
        DisclosureSummary.model_validate(
            disclosure_payload()
            | {"is_correction": is_correction, "correction_kind": correction_kind}
        )
    with pytest.raises(ValidationError):
        NormalizedReportName(
            normalized_type="convertible_bond_issuance_decision",
            is_correction=is_correction,
            correction_kind=correction_kind,
        )


def test_event_status_matches_explicit_latest_snapshot_status() -> None:
    event = event_factory()
    payload = event.model_dump()
    payload["latest_snapshot"]["status"] = EventStatus.WITHDRAWN
    payload["snapshot_history"][-1]["status"] = EventStatus.WITHDRAWN
    with pytest.raises(ValidationError):
        CBEvent.model_validate(payload)


def test_bundle_binds_correction_metadata_and_withdrawal_status_to_event() -> None:
    corrected_event = event_factory()
    original_disclosure = DisclosureSummary.model_validate(
        disclosure_payload()
        | {"is_correction": False, "correction_kind": CorrectionKind.NONE}
    )
    with pytest.raises(ValidationError):
        AnalysisInputBundle(
            disclosure=original_disclosure,
            event=corrected_event,
            recent_events=[corrected_event],
            f1_history_complete=False,
        )
    withdrawal = DisclosureSummary.model_validate(
        disclosure_payload() | {"correction_kind": CorrectionKind.WITHDRAWAL}
    )
    with pytest.raises(ValidationError):
        AnalysisInputBundle(
            disclosure=withdrawal,
            event=corrected_event,
            recent_events=[corrected_event],
            f1_history_complete=False,
        )


def test_bundle_accepts_withdrawal_event_without_fabricated_d2_status_source() -> None:
    original = event_factory(correction_count=0)
    withdrawal_snapshot = snapshot_factory(
        "20260711000003", receipt_date=date(2026, 7, 11), status=None
    )
    withdrawal = DisclosureSummary.model_validate(
        disclosure_payload()
        | {
            "submission_id": withdrawal_snapshot.submission_id,
            "receipt_date": withdrawal_snapshot.receipt_date,
            "correction_kind": CorrectionKind.WITHDRAWAL,
        }
    )
    match = match_or_create_event(
        withdrawal,
        withdrawal_snapshot,
        EventRegistry(events=[original]),
    )
    assert match.event is not None

    bundle = AnalysisInputBundle(
        disclosure=withdrawal,
        event=match.event,
        recent_events=[match.event],
        f1_history_complete=False,
    )

    assert bundle.event.status is EventStatus.WITHDRAWN
    assert bundle.event.latest_snapshot.status is None
    assert "status" not in bundle.event.latest_snapshot.sources


def test_analysis_result_rejects_duplicate_signal_codes() -> None:
    f1 = SignalEvaluation(code="F1", evaluation_status=EvaluationStatus.NOT_TRIGGERED)
    with pytest.raises(ValidationError):
        AnalysisResult.model_validate(
            _analysis_result_payload(correction_count=0, signals=[f1, f1])
        )


@pytest.mark.parametrize(
    ("correction_count", "status"),
    [
        (0, EvaluationStatus.NOT_TRIGGERED),
        (1, EvaluationStatus.NOT_APPLICABLE),
    ],
)
def test_analysis_result_enforces_f5_applicability(
    correction_count: int, status: EvaluationStatus
) -> None:
    with pytest.raises(ValidationError):
        AnalysisResult.model_validate(
            _analysis_result_payload(
                correction_count=correction_count,
                signals=[SignalEvaluation(code="F5", evaluation_status=status)],
            )
        )


# Requirements: ORIGINAL:10,16 · DESIGN:6.9
def test_event_registry_rejects_duplicate_ids_and_overlapping_submission_membership() -> (
    None
):
    event = event_factory(event_id="evt-a")
    same_id = event.model_copy(update={"event_id": "evt-a"})
    with pytest.raises(ValidationError):
        EventRegistry(events=[event, same_id])
    overlapping = event.model_copy(update={"event_id": "evt-b"})
    with pytest.raises(ValidationError):
        EventRegistry(events=[event, overlapping])


def test_complete_f1_history_rejects_distinct_events_sharing_a_submission() -> None:
    current = event_factory(event_id="evt-current")
    overlapping = current.model_copy(update={"event_id": "evt-overlap"})
    with pytest.raises(ValidationError):
        AnalysisInputBundle(
            disclosure=DisclosureSummary.model_validate(disclosure_payload()),
            event=current,
            recent_events=[current, overlapping],
            f1_history_complete=True,
        )


# Requirements: DESIGN:7,9,15
def test_replay_manifest_and_bundle_accept_approved_stage_bounded_shape() -> None:
    bundle = ReplayBundle.model_validate(_valid_replay_payload())
    assert bundle.manifest.watchlist_path == "config/watchlist.csv"
    assert bundle.stage.name == "T2"
    assert bundle.artifact_bytes(_REPLAY_FINANCIAL_PATH) == _REPLAY_FINANCIAL_BYTES
    with pytest.raises(KeyError):
        bundle.artifact_bytes(f"./{_REPLAY_FINANCIAL_PATH}")


def test_replay_runtime_artifact_non_utf8_bytes_round_trip_as_base64url() -> None:
    document_bytes = b"%PDF-1.7\n\xff\xfe\x00binary"
    artifact = ReplayRuntimeArtifact(
        relative_path="documents/20260710000002.pdf",
        sha256=hashlib.sha256(document_bytes).hexdigest(),
        data=document_bytes,
        role="document",
        namespace=None,
    )

    serialized = artifact.model_dump_json()
    restored = ReplayRuntimeArtifact.model_validate_json(serialized)

    assert json.loads(serialized)["data"] == "JVBERi0xLjcK__4AYmluYXJ5"
    assert ReplayRuntimeArtifact.model_json_schema()["properties"]["data"][
        "format"
    ] == ("base64url")
    assert restored == artifact
    assert restored.data == document_bytes


def test_replay_runtime_artifact_rejects_base64_text_in_python_mode() -> None:
    payload = {
        "relative_path": "documents/20260710000002.pdf",
        "sha256": hashlib.sha256(b"f").hexdigest(),
        "data": "Zg==",
        "role": "document",
        "namespace": None,
    }

    with pytest.raises(ValidationError) as error:
        ReplayRuntimeArtifact.model_validate(payload)

    assert error.value.errors()[0]["type"] == "bytes_type"


def test_replay_runtime_artifact_rejects_malformed_base64url_json() -> None:
    malformed = b"not-base64!"
    payload = {
        "schema_version": "1.0",
        "relative_path": "documents/20260710000002.pdf",
        "sha256": hashlib.sha256(malformed).hexdigest(),
        "data": malformed.decode("ascii"),
        "role": "document",
        "namespace": None,
    }

    with pytest.raises(ValidationError, match="base64"):
        ReplayRuntimeArtifact.model_validate_json(json.dumps(payload))


@pytest.mark.parametrize(
    ("encoded", "decoded"),
    [
        ("/w==", b"\xff"),
        ("+w==", b"\xfb"),
        ("Zg=", b"f"),
        ("Zg===", b"f"),
    ],
)
def test_replay_runtime_artifact_rejects_noncanonical_base64url_json(
    encoded: str,
    decoded: bytes,
) -> None:
    payload = {
        "schema_version": "1.0",
        "relative_path": "documents/20260710000002.pdf",
        "sha256": hashlib.sha256(decoded).hexdigest(),
        "data": encoded,
        "role": "document",
        "namespace": None,
    }

    with pytest.raises(ValidationError, match="canonical base64url"):
        ReplayRuntimeArtifact.model_validate_json(json.dumps(payload))


def test_replay_array_inputs_are_canonicalized_to_immutable_tuples() -> None:
    payload = _valid_replay_payload()
    payload["runtime_artifacts"] = list(payload["runtime_artifacts"])

    bundle = ReplayBundle.model_validate(payload)
    restored = ReplayBundle.model_validate_json(bundle.model_dump_json())

    collections = (
        bundle.manifest.stages,
        bundle.manifest.files,
        bundle.stage.visible_submission_ids,
        bundle.disclosures,
        bundle.cb_records,
        bundle.financial_candidates,
        bundle.history_events,
        bundle.runtime_artifacts,
    )
    assert all(isinstance(collection, tuple) for collection in collections)
    assert restored == bundle


def test_replay_validated_closure_collections_cannot_be_mutated() -> None:
    bundle = ReplayBundle.model_validate(_valid_replay_payload())
    collections = (
        bundle.manifest.stages,
        bundle.manifest.files,
        bundle.stage.visible_submission_ids,
        bundle.disclosures,
        bundle.cb_records,
        bundle.financial_candidates,
        bundle.history_events,
        bundle.runtime_artifacts,
    )

    for collection in collections:
        with pytest.raises(AttributeError):
            collection.clear()
        with pytest.raises(AttributeError):
            collection.append(collection[0])
        with pytest.raises(TypeError):
            collection[0] = collection[0]


def test_replay_history_event_membership_is_deeply_immutable() -> None:
    bundle = ReplayBundle.model_validate(_valid_replay_payload())
    event = bundle.history_events[0]
    restored = ReplayBundle.model_validate_json(bundle.model_dump_json())

    assert isinstance(event.submission_ids, tuple)
    assert isinstance(event.snapshot_history, tuple)
    assert restored.history_events[0] == event
    with pytest.raises(AttributeError):
        event.submission_ids.clear()
    with pytest.raises(AttributeError):
        event.snapshot_history.append(event.latest_snapshot)
    with pytest.raises(TypeError):
        event.snapshot_history[0] = event.latest_snapshot


@pytest.mark.parametrize(
    "mutation",
    [
        "duplicate_path",
        "tampered_bytes",
        "manifest_digest_mismatch",
        "missing_candidate_artifact",
        "wrong_role",
        "extra_artifact",
        "missing_declared_artifact",
    ],
)
def test_replay_bundle_requires_exact_verified_runtime_artifact_closure(
    mutation: str,
) -> None:
    payload = _valid_replay_payload()
    raw_artifacts = payload["runtime_artifacts"]
    assert isinstance(raw_artifacts, tuple)
    artifacts = [dict(item) for item in raw_artifacts]
    manifest = payload["manifest"]
    assert isinstance(manifest, dict)
    files = manifest["files"]
    assert isinstance(files, list)
    if mutation == "duplicate_path":
        artifacts.append(dict(artifacts[0]))
    elif mutation == "tampered_bytes":
        artifacts[0]["data"] = b"tampered"
    elif mutation == "manifest_digest_mismatch":
        files[0]["sha256"] = "a" * 64
    elif mutation == "missing_candidate_artifact":
        artifacts.clear()
    elif mutation == "wrong_role":
        artifacts[0]["role"] = "document"
    elif mutation == "extra_artifact":
        artifacts.append(
            {
                "relative_path": "documents/extra.pdf",
                "sha256": (
                    "43cc23fa52b87b4cc1d02b5b114154151d6adddb17c9fddc06b027fa99e24008"
                ),
                "data": b"document",
                "role": "document",
                "namespace": None,
            }
        )
    else:
        files.append(
            {
                "path": "documents/missing.pdf",
                "sha256": "a" * 64,
            }
        )
    payload["runtime_artifacts"] = tuple(artifacts)

    with pytest.raises(ValidationError):
        ReplayBundle.model_validate(payload)


def test_replay_stage_requires_timezone_aware_datetime() -> None:
    with pytest.raises(ValidationError):
        ReplayStage(
            name="T1",
            as_of_datetime=datetime(2026, 7, 1, 18, 0),
            visible_submission_ids=[],
        )


def test_replay_manifest_rejects_duplicate_nonmonotonic_or_shrinking_stages() -> None:
    payload = _valid_replay_payload()["manifest"]
    payload["stages"][1]["name"] = "T1"
    with pytest.raises(ValidationError):
        ReplayManifest.model_validate(payload)
    payload = _valid_replay_payload()["manifest"]
    payload["stages"][1]["as_of_datetime"] = payload["stages"][0]["as_of_datetime"]
    with pytest.raises(ValidationError):
        ReplayManifest.model_validate(payload)
    payload = _valid_replay_payload()["manifest"]
    payload["stages"][1]["visible_submission_ids"] = []
    with pytest.raises(ValidationError):
        ReplayManifest.model_validate(payload)


@pytest.mark.parametrize(
    "mutation",
    [
        "case",
        "scope",
        "stage",
        "invisible_disclosure",
        "invisible_snapshot",
        "future_disclosure",
        "future_history",
        "future_financial",
    ],
)
def test_replay_bundle_rejects_context_mismatch_and_future_or_invisible_records(
    mutation: str,
) -> None:
    payload = _valid_replay_payload()
    if mutation == "case":
        payload["case_id"] = "other-case"
    elif mutation == "scope":
        payload["scope"] = AnalysisScope.PILOT
    elif mutation == "stage":
        payload["stage"]["name"] = "missing"
    elif mutation == "invisible_disclosure":
        payload["disclosures"][0]["submission_id"] = "20990101000001"
    elif mutation == "invisible_snapshot":
        payload["cb_records"][0]["submission_id"] = "20990101000002"
        for source in payload["cb_records"][0]["sources"].values():
            source["source_submission_id"] = "20990101000002"
    elif mutation == "future_disclosure":
        payload["disclosures"][1]["receipt_date"] = date(2026, 7, 11)
        payload["cb_records"][1]["receipt_date"] = date(2026, 7, 11)
    elif mutation == "future_history":
        payload["history_events"] = [
            event_factory(
                event_id="future",
                receipt_date=date(2026, 7, 11),
                submission_prefix="209901010000",
            ).model_dump()
        ]
    else:
        payload["financial_candidates"][0]["receipt_date"] = date(2026, 7, 11)
    with pytest.raises(ValidationError):
        ReplayBundle.model_validate(payload)


# Requirements: ORIGINAL:19.4,21.2 · DESIGN:7.2,19.3
def test_portfolio_analysis_rejects_cross_scope_or_cross_run_metric() -> None:
    pilot_metric = PortfolioMetric(
        run_id="run-pilot",
        scope=AnalysisScope.PILOT,
        metric_code="event_count",
        dimension=None,
    )
    with pytest.raises(ValidationError):
        PortfolioAnalysis(
            run_id="run-watchlist",
            scope=AnalysisScope.WATCHLIST,
            company_count=8,
            query_start_date=date(2026, 1, 1),
            query_end_date=date(2026, 7, 10),
            metrics=[pilot_metric],
        )


def test_portfolio_analysis_rejects_reversed_dates_invalid_dimensions_and_duplicate_metrics() -> (
    None
):
    with pytest.raises(ValidationError):
        PortfolioAnalysis(
            run_id="run-1",
            scope=AnalysisScope.WATCHLIST,
            company_count=8,
            query_start_date=date(2026, 7, 11),
            query_end_date=date(2026, 7, 10),
        )
    with pytest.raises(ValidationError):
        PortfolioMetric(
            run_id="run-1",
            scope=AnalysisScope.WATCHLIST,
            metric_code="dimension_count",
            dimension="maturity_options",
        )
    metric = PortfolioMetric(
        run_id="run-1",
        scope=AnalysisScope.WATCHLIST,
        metric_code="dimension_count",
        dimension=ChangeDimension.AMOUNT,
    )
    with pytest.raises(ValidationError):
        PortfolioAnalysis(
            run_id="run-1",
            scope=AnalysisScope.WATCHLIST,
            company_count=8,
            query_start_date=date(2026, 1, 1),
            query_end_date=date(2026, 7, 10),
            metrics=[metric, metric],
        )


# Requirements: ORIGINAL:14,21 · DESIGN:6
@pytest.mark.parametrize("field", ["counterparty_metadata", "raw_values"])
def test_snapshot_rejects_non_json_exchange_values_at_validation(field: str) -> None:
    payload = snapshot_factory().model_dump()
    payload[field] = {"bad": object()}
    with pytest.raises(ValidationError):
        CBSubmissionSnapshot.model_validate(payload)


def test_signal_and_evidence_reject_non_json_exchange_values_at_validation() -> None:
    with pytest.raises(ValidationError):
        SignalEvaluation(
            code="F2",
            evaluation_status=EvaluationStatus.TRIGGERED,
            value=object(),
        )
    with pytest.raises(ValidationError):
        EvidenceRecord(
            evidence_id="ev-1",
            run_id="run-1",
            claim_code="F2",
            stage="T2",
            evidence_phase="source",
            source_type="financial_api",
            raw_value={object()},
        )


@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        float("-inf"),
        {"nested": [float("nan")]},
        Decimal("Infinity"),
    ],
)
def test_exchange_values_reject_non_finite_numbers(value: object) -> None:
    with pytest.raises(ValidationError):
        SignalEvaluation(
            code="F2",
            evaluation_status=EvaluationStatus.TRIGGERED,
            value=value,
        )


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-Infinity"])
def test_numeric_field_change_rejects_non_finite_numeric_strings(value: str) -> None:
    with pytest.raises(ValidationError):
        FieldChange(
            dimension=ChangeDimension.AMOUNT,
            field="amount_krw",
            before=value,
            after="1",
            direction="decrease",
        )


def test_representative_exchange_models_dump_to_json() -> None:
    snapshot = snapshot_factory()
    signal = SignalEvaluation(
        code="F2",
        evaluation_status=EvaluationStatus.TRIGGERED,
        value=Decimal("10.5"),
        threshold=Decimal("10.0"),
    )
    evidence = EvidenceRecord(
        evidence_id="ev-1",
        run_id="run-1",
        claim_code="F2",
        stage="T2",
        evidence_phase="source",
        source_type="financial_api",
        raw_value="10.5",
        normalized_value=Decimal("10.5"),
        result={"triggered": True},
    )
    assert snapshot.model_dump_json()
    assert json.loads(signal.model_dump_json())["value"] == "10.5"
    assert json.loads(evidence.model_dump_json())["normalized_value"] == "10.5"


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
    extraction = DocumentExtraction(
        submission_id="20260710000002", extraction_confidence=ConfidenceLevel.HIGH
    )
    draft = EvidenceDraft(
        run_id="run-1",
        claim_code="F5",
        source_type="dart",
        confidence=ConfidenceLevel.MEDIUM,
    )
    metric = PortfolioMetric(
        run_id="run-1",
        scope=AnalysisScope.PILOT,
        metric_code="m",
        dimension=ChangeDimension.AMOUNT,
        notes="note",
    )
    portfolio = PortfolioAnalysis(
        run_id="run-1",
        scope=AnalysisScope.PILOT,
        company_count=1,
        query_start_date=date(2026, 1, 1),
        query_end_date=date(2026, 7, 10),
        correction_submission_count=2,
        compound_change_event_count=1,
        metrics=[metric],
    )
    assert extraction.model_dump(mode="json")["extraction_confidence"] == "high"
    assert draft.model_dump(mode="json")["confidence"] == "medium"
    payload = portfolio.model_dump(mode="json")
    assert payload["correction_submission_count"] == 2
    assert payload["compound_change_event_count"] == 1
    assert payload["metrics"][0]["dimension"] == "amount"
    assert payload["metrics"][0]["notes"] == "note"


def test_document_snapshot_field_requires_a_locator() -> None:
    with pytest.raises(ValidationError, match="page or section"):
        DocumentSnapshotField(
            field="bond_round",
            value="20",
            evidence_text="회차 20",
            source_page=None,
            source_section=None,
        )


def test_original_reference_requires_nonblank_evidence_and_locator() -> None:
    reference = DocumentOriginalReference(
        first_submission_date=date(2026, 5, 26),
        evidence_text="최초제출일 2026년 05월 26일",
        source_page=None,
        source_section="정정신고 2번",
    )
    assert reference.first_submission_date == date(2026, 5, 26)

    for mutation in ("blank_evidence", "no_locator"):
        payload = reference.model_dump()
        if mutation == "blank_evidence":
            payload["evidence_text"] = " "
        else:
            payload["source_page"] = None
            payload["source_section"] = None
        with pytest.raises(ValidationError):
            DocumentOriginalReference.model_validate(payload)


def test_document_extraction_rejects_invalid_or_duplicate_snapshot_fields() -> None:
    field = DocumentSnapshotField(
        field="bond_round",
        value="20",
        evidence_text="회차 20",
        source_page=0,
        source_section=None,
    )
    with pytest.raises(ValidationError, match="unique"):
        DocumentExtraction(
            submission_id="20260526000523",
            snapshot_fields=(field, field),
        )
    with pytest.raises(ValidationError, match="canonical"):
        DocumentSnapshotField(
            field="not_supported",
            value="20",
            evidence_text="unsupported",
            source_page=0,
            source_section=None,
        )
    with pytest.raises(ValidationError):
        DocumentSnapshotField(
            field="bond_round",
            value=None,
            evidence_text="회차",
            source_page=0,
            source_section=None,
        )


def test_valid_json_handoff_fixture_validates() -> None:
    fixture = Path(__file__).parent / "fixtures" / "valid_analysis_input.json"
    bundle = AnalysisInputBundle.model_validate_json(
        fixture.read_text(encoding="utf-8")
    )
    assert bundle.event.latest_snapshot.submission_id == bundle.disclosure.submission_id
    assert bundle.f1_history_complete is True
    assert {event.event_id for event in bundle.recent_events} == {
        "evt-001",
        "evt-prior-001",
    }
    assert bundle.financial_snapshot is not None
    assert bundle.financial_snapshot.lineage
    assert (
        bundle.event.latest_snapshot.sources["amount_krw"].source_submission_id
        == "20260710000002"
    )
