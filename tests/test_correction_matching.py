from __future__ import annotations

from datetime import date

import pytest

from signaldart.event_registry import (
    DeterministicIdCollision,
    create_event,
    match_or_create_event,
)
from signaldart.schemas import CorrectionKind, DisclosureSummary, EventRegistry, WarningCode
from tests.factories import disclosure_payload, snapshot_factory


def _disclosure(
    submission_id: str,
    *,
    receipt_date: date,
    correction: bool,
    kind: CorrectionKind | None = None,
    corp_code: str = "00126380",
) -> DisclosureSummary:
    return DisclosureSummary.model_validate(
        disclosure_payload()
        | {
            "submission_id": submission_id,
            "receipt_date": receipt_date,
            "corp_code": corp_code,
            "is_correction": correction,
            "correction_kind": kind or (
                CorrectionKind.CONTENT if correction else CorrectionKind.NONE
            ),
        }
    )


def _original_event():
    snapshot = snapshot_factory("20260701000001", receipt_date=date(2026, 7, 1))
    return create_event(
        _disclosure(snapshot.submission_id, receipt_date=snapshot.receipt_date, correction=False),
        snapshot,
        (),
    )


def test_exact_stable_keys_link_a_correction_to_its_unique_existing_event() -> None:
    """Removing the stable-key comparison must leave this correction unmatched."""
    event = _original_event()
    correction = snapshot_factory("20260710000002", receipt_date=date(2026, 7, 10))

    result = match_or_create_event(
        _disclosure(correction.submission_id, receipt_date=correction.receipt_date, correction=True),
        correction,
        EventRegistry(events=[event]),
    )

    assert result.matched is True
    assert result.event is not None
    assert result.event.event_id == event.event_id
    assert result.event.submission_ids == ["20260701000001", "20260710000002"]


def test_one_shared_stable_key_is_enough_when_all_other_keys_are_missing() -> None:
    """Requiring all three keys would reject a valid partially populated correction."""
    event = _original_event()
    correction = snapshot_factory("20260710000002", receipt_date=date(2026, 7, 10)).model_copy(
        update={"bond_kind": None, "board_decision_date": None}
    )

    result = match_or_create_event(
        _disclosure(correction.submission_id, receipt_date=correction.receipt_date, correction=True),
        correction,
        EventRegistry(events=[event]),
    )

    assert result.matched is True
    assert result.event is not None


@pytest.mark.parametrize("mutation", ["conflict", "missing_anchor", "ambiguous", "other_company"])
def test_invalid_correction_candidates_remain_unmatched_without_an_event(mutation: str) -> None:
    """Dropping a matching guardrail must never fabricate a correction diff/event."""
    event = _original_event()
    correction = snapshot_factory("20260710000002", receipt_date=date(2026, 7, 10))
    events = [event]
    if mutation == "conflict":
        correction = correction.model_copy(update={"bond_round": "9"})
    elif mutation == "missing_anchor":
        correction = correction.model_copy(
            update={"board_decision_date": None, "bond_round": None}
        )
    elif mutation == "ambiguous":
        second_snapshot = snapshot_factory("20260702000001", receipt_date=date(2026, 7, 2))
        second = create_event(
            _disclosure(
                second_snapshot.submission_id,
                receipt_date=second_snapshot.receipt_date,
                correction=False,
            ),
            second_snapshot,
            {event.event_id},
        )
        events.append(second)
    else:
        other_snapshot = snapshot_factory(
            "20260702000001", receipt_date=date(2026, 7, 2)
        ).model_copy(update={"corp_code": "00999999"})
        other_event = create_event(
            _disclosure(
                other_snapshot.submission_id,
                receipt_date=other_snapshot.receipt_date,
                correction=False,
                corp_code="00999999",
            ),
            other_snapshot,
            (),
        )
        events = [other_event]

    result = match_or_create_event(
        _disclosure(correction.submission_id, receipt_date=correction.receipt_date, correction=True),
        correction,
        EventRegistry(events=events),
    )

    assert result.matched is False
    assert result.event is None
    assert result.warning_codes == [WarningCode.UNMATCHED_CORRECTION]


def test_original_creates_base_id_and_complete_base_collision_uses_submission_suffix() -> None:
    """Changing collision handling would merge distinct original issuances."""
    snapshot = snapshot_factory("20260701000001", receipt_date=date(2026, 7, 1))
    disclosure = _disclosure(snapshot.submission_id, receipt_date=snapshot.receipt_date, correction=False)

    event = create_event(disclosure, snapshot, {"CB-00126380-20260709-3"})

    assert event.event_id == "CB-00126380-20260709-3-20260701"


def test_full_event_id_collision_is_rejected_not_silently_merged() -> None:
    """Replacing collision failure with reuse would conflate two original issuances."""
    snapshot = snapshot_factory("20260701000001", receipt_date=date(2026, 7, 1))
    disclosure = _disclosure(snapshot.submission_id, receipt_date=snapshot.receipt_date, correction=False)

    with pytest.raises(DeterministicIdCollision):
        create_event(
            disclosure,
            snapshot,
            {"CB-00126380-20260709-3", "CB-00126380-20260709-3-20260701"},
        )
