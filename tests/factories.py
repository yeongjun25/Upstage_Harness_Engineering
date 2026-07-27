from __future__ import annotations

from datetime import date
from decimal import Decimal

from signaldart.schemas import (
    CBEvent,
    CBSubmissionSnapshot,
    CollateralTerms,
    CorrectionKind,
    DisclosureSummary,
    EventStatus,
    F5_CANONICAL_PATHS,
    SourceLocation,
    UseOfProceeds,
)


def disclosure_payload() -> dict[str, object]:
    return {
        "submission_id": "20260710000002",
        "corp_code": "00126380",
        "corp_name": "Example Corp",
        "receipt_date": date(2026, 7, 10),
        "raw_report_name": "[기재정정]전환사채권발행결정",
        "normalized_type": "convertible_bond_issuance_decision",
        "is_correction": True,
        "correction_kind": CorrectionKind.CONTENT,
    }


def snapshot_factory(
    submission_id: str = "20260710000002",
    *,
    receipt_date: date = date(2026, 7, 10),
    counterparty_entity: str | None = "Example Fund",
    put_option: str | None = "Holder put at 100%",
    call_option: str | None = "Issuer call at 110%",
    status: EventStatus | None = EventStatus.ACTIVE,
    field_presence_overrides: dict[str, bool] | None = None,
) -> CBSubmissionSnapshot:
    present_paths = {
        "bond_round",
        "bond_kind",
        "board_decision_date",
        "amount_krw",
        "coupon_rate_pct",
        "maturity_rate_pct",
        "payment_date",
        "maturity_date",
        "conversion_start_date",
        "conversion_end_date",
        "conversion_price_krw",
        "use_of_proceeds.operating_krw",
        "use_of_proceeds.other_krw",
        "counterparty_entity",
        "counterparty_metadata",
        "repayment_method",
        "collateral.exists",
        "collateral.amount_krw",
    }
    if put_option is not None:
        present_paths.add("put_option")
    if call_option is not None:
        present_paths.add("call_option")
    if counterparty_entity is None:
        present_paths.discard("counterparty_entity")
    if status is None:
        present_paths.discard("status")
    else:
        present_paths.add("status")
    field_presence = {path: path in present_paths for path in F5_CANONICAL_PATHS}
    field_presence.update(field_presence_overrides or {})
    sources = {
        path: SourceLocation(
            source_type="dart_api",
            source_submission_id=submission_id,
            source_path=f"cb.{path}",
        )
        for path, present in field_presence.items()
        if present
    }
    return CBSubmissionSnapshot(
        submission_id=submission_id,
        corp_code="00126380",
        receipt_date=receipt_date,
        bond_round="3",
        bond_kind="convertible_bond",
        board_decision_date=date(2026, 7, 9),
        amount_krw=10_000_000_000,
        coupon_rate_pct=Decimal("1.25"),
        maturity_rate_pct=Decimal("3.50"),
        payment_date=date(2026, 7, 20),
        maturity_date=date(2031, 7, 20),
        conversion_start_date=date(2027, 7, 20),
        conversion_end_date=date(2031, 6, 20),
        conversion_price_krw=5_000,
        use_of_proceeds=UseOfProceeds(operating_krw=0, other_krw=None),
        counterparty_entity=counterparty_entity,
        counterparty_metadata={"country": "KR"},
        repayment_method="lump_sum",
        put_option=put_option,
        call_option=call_option,
        collateral=CollateralTerms(exists=False, amount_krw=0),
        status=status,
        raw_values={"amount": "10000000000"},
        field_presence=field_presence,
        sources=sources,
    )


def event_factory(
    correction_count: int = 1,
    *,
    event_id: str = "evt-001",
    receipt_date: date = date(2026, 7, 10),
    submission_prefix: str = "202607100000",
) -> CBEvent:
    snapshots = [snapshot_factory(f"{submission_prefix}01", receipt_date=receipt_date)]
    for number in range(correction_count):
        snapshots.append(
            snapshot_factory(
                f"{submission_prefix}{number + 2:02d}",
                receipt_date=receipt_date,
            )
        )
    return CBEvent(
        event_id=event_id,
        corp_code="00126380",
        original_submission_id=snapshots[0].submission_id,
        latest_submission_id=snapshots[-1].submission_id,
        submission_ids=[snapshot.submission_id for snapshot in snapshots],
        correction_count=correction_count,
        status=EventStatus.ACTIVE,
        latest_snapshot=snapshots[-1],
        snapshot_history=snapshots,
    )
