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
    SourceLocation,
    UseOfProceeds,
)


def disclosure_payload() -> dict[str, object]:
    return {
        "submission_id": "20260710000002",
        "corp_code": "00126380",
        "corp_name": "Example Corp",
        "receipt_date": "2026-07-10",
        "raw_report_name": "[기재정정]전환사채권발행결정",
        "normalized_type": "CB_ISSUANCE_DECISION",
        "is_correction": True,
        "correction_kind": "content_correction",
    }


def snapshot_factory(submission_id: str = "20260710000002") -> CBSubmissionSnapshot:
    return CBSubmissionSnapshot(
        submission_id=submission_id,
        corp_code="00126380",
        receipt_date=date(2026, 7, 10),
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
        counterparty_entity="Example Fund",
        counterparty_metadata={"country": "KR"},
        repayment_method="lump_sum",
        put_option=False,
        call_option=True,
        collateral=CollateralTerms(exists=False, amount_krw=0),
        status=EventStatus.ACTIVE,
        raw_values={"amount": "10000000000"},
        field_presence={"use_of_proceeds.other_krw": True},
        sources={
            "amount_krw": SourceLocation(
                source_type="dart_api",
                source_submission_id=submission_id,
                source_path="cb.amount",
            )
        },
    )


def event_factory(correction_count: int = 1) -> CBEvent:
    snapshots = [snapshot_factory("20260710000001")]
    for number in range(correction_count):
        snapshots.append(snapshot_factory(f"202607100000{number + 2:02d}"))
    return CBEvent(
        event_id="evt-001",
        corp_code="00126380",
        original_submission_id=snapshots[0].submission_id,
        latest_submission_id=snapshots[-1].submission_id,
        submission_ids=[snapshot.submission_id for snapshot in snapshots],
        correction_count=correction_count,
        status=EventStatus.ACTIVE,
        latest_snapshot=snapshots[-1],
        snapshot_history=snapshots,
    )
