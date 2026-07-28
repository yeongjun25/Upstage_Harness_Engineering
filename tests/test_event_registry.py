from __future__ import annotations

from datetime import date

import pytest

from signaldart.event_registry import (
    apply_snapshot,
    count_cb_events,
    create_event,
    replace_event,
)
from signaldart.schemas import CorrectionKind, DisclosureSummary, EventRegistry, EventStatus
from tests.factories import disclosure_payload, snapshot_factory


def _original_event(
    submission_id: str = "20260701000001",
    receipt_date: date = date(2026, 7, 1),
    board_decision_date: date = date(2026, 7, 9),
):
    snapshot = snapshot_factory(
        submission_id, receipt_date=receipt_date
    ).model_copy(update={"board_decision_date": board_decision_date})
    disclosure = DisclosureSummary.model_validate(
        disclosure_payload()
        | {
            "submission_id": submission_id,
            "receipt_date": receipt_date,
            "is_correction": False,
            "correction_kind": CorrectionKind.NONE,
        }
    )
    return create_event(disclosure, snapshot, EventRegistry())


def test_apply_snapshot_keeps_immutable_chronological_history_and_deduplicates_submission() -> None:
    """Appending duplicates or mutating the original would corrupt D3 version history."""
    original = _original_event()
    first = snapshot_factory("20260705000002", receipt_date=date(2026, 7, 5))
    second = snapshot_factory("20260710000003", receipt_date=date(2026, 7, 10))

    updated = apply_snapshot(apply_snapshot(original, first), second)

    assert original.submission_ids == ("20260701000001",)
    assert updated.submission_ids == (
        "20260701000001",
        "20260705000002",
        "20260710000003",
    )
    assert updated.correction_count == 2
    assert apply_snapshot(updated, second) == updated


def test_apply_snapshot_rejects_an_out_of_order_correction() -> None:
    """Allowing receipt dates to go backwards would violate deterministic D3 ordering."""
    event = _original_event()
    earlier = snapshot_factory("20260630000002", receipt_date=date(2026, 6, 30))

    with pytest.raises(ValueError, match="chronological"):
        apply_snapshot(event, earlier)


def test_withdrawal_updates_event_status_without_inventing_a_snapshot_status_source() -> None:
    """Treating withdrawal as a new event or fabricating D2 provenance loses history."""
    event = _original_event()
    withdrawal = snapshot_factory(
        "20260710000002", receipt_date=date(2026, 7, 10), status=None
    )

    updated = apply_snapshot(event, withdrawal, status=EventStatus.WITHDRAWN)

    assert updated.status is EventStatus.WITHDRAWN
    assert len(updated.snapshot_history) == 2
    assert updated.latest_snapshot.status is None
    assert "status" not in updated.latest_snapshot.sources


def test_replace_event_returns_new_registry_and_rejects_unknown_event() -> None:
    """Replacing a missing ID must not append a duplicate logical event."""
    original = _original_event()
    updated = apply_snapshot(
        original, snapshot_factory("20260710000002", receipt_date=date(2026, 7, 10))
    )
    registry = EventRegistry(events=[original])

    replaced = replace_event(registry, updated)

    assert registry.events == [original]
    assert replaced.events == [updated]
    with pytest.raises(ValueError, match="not found"):
        replace_event(EventRegistry(), updated)


def test_replace_event_rejects_an_unrelated_event_reusing_the_same_id() -> None:
    """Event ID equality alone must not authorize logical-event replacement."""
    original = _original_event()
    unrelated = _original_event(
        "20260702000001", date(2026, 7, 2), date(2026, 7, 10)
    ).model_copy(update={"event_id": original.event_id})

    with pytest.raises(ValueError, match="identity"):
        replace_event(EventRegistry(events=[original]), unrelated)


def test_f1_count_uses_original_receipt_date_and_includes_only_the_364_day_boundary() -> None:
    """Using latest correction dates would inflate the complete F1 history window."""
    as_of = date(2026, 7, 28)
    boundary = _original_event(
        "20250729000001", as_of.fromordinal(as_of.toordinal() - 364), date(2025, 7, 29)
    )
    too_old = _original_event(
        "20250728000001", as_of.fromordinal(as_of.toordinal() - 365), date(2025, 7, 28)
    )
    recent_correction = apply_snapshot(
        too_old, snapshot_factory("20260727000002", receipt_date=date(2026, 7, 27))
    )
    current = _original_event("20260728000001", as_of, date(2026, 7, 28))

    registry = EventRegistry(events=[boundary, recent_correction, current])

    assert count_cb_events(registry, "00126380", as_of) == 2
