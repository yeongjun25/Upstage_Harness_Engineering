from __future__ import annotations

from datetime import date

import pytest

from signaldart.event_registry import (
    DeterministicIdCollision,
    create_event,
    match_linked_correction,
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
        EventRegistry(),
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
    assert result.event.submission_ids == (
        "20260701000001",
        "20260710000002",
    )


def test_document_link_matches_exact_original_even_when_board_date_changed() -> None:
    event = _original_event()
    correction = snapshot_factory(
        "20260710000002",
        receipt_date=date(2026, 7, 10),
    ).model_copy(update={"board_decision_date": date(2026, 7, 8)})

    result = match_linked_correction(
        _disclosure(
            correction.submission_id,
            receipt_date=correction.receipt_date,
            correction=True,
        ),
        correction,
        EventRegistry(events=[event]),
        event.original_submission_id,
    )

    assert result.matched is True
    assert result.event is not None
    assert result.event.original_submission_id == event.original_submission_id


@pytest.mark.parametrize(
    "mutation",
    ["missing", "original_report", "cross_corp", "nonchronological"],
)
def test_linked_correction_rejects_invalid_provenance(mutation: str) -> None:
    event = _original_event()
    correction = snapshot_factory(
        "20260710000002",
        receipt_date=date(2026, 7, 10),
    )
    disclosure = _disclosure(
        correction.submission_id,
        receipt_date=correction.receipt_date,
        correction=True,
    )
    original_id = event.original_submission_id
    if mutation == "missing":
        original_id = "20260101000001"
    elif mutation == "original_report":
        disclosure = _disclosure(
            correction.submission_id,
            receipt_date=correction.receipt_date,
            correction=False,
        )
    elif mutation == "cross_corp":
        correction = correction.model_copy(update={"corp_code": "00999999"})
        disclosure = _disclosure(
            correction.submission_id,
            receipt_date=correction.receipt_date,
            correction=True,
            corp_code="00999999",
        )
    else:
        correction = correction.model_copy(
            update={"receipt_date": date(2026, 6, 30)}
        )
        disclosure = _disclosure(
            correction.submission_id,
            receipt_date=correction.receipt_date,
            correction=True,
        )

    with pytest.raises(ValueError):
        match_linked_correction(
            disclosure,
            correction,
            EventRegistry(events=[event]),
            original_id,
        )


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
            EventRegistry(events=[event]),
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
            EventRegistry(),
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

    occupied_snapshot = snapshot_factory(
        "20260601000001", receipt_date=date(2026, 6, 1)
    )
    occupied = create_event(
        _disclosure(
            occupied_snapshot.submission_id,
            receipt_date=occupied_snapshot.receipt_date,
            correction=False,
        ),
        occupied_snapshot,
        EventRegistry(),
    )
    event = create_event(disclosure, snapshot, EventRegistry(events=[occupied]))

    assert event.event_id == "CB-00126380-20260709-3-20260701"


def test_full_event_id_collision_is_rejected_not_silently_merged() -> None:
    """Replacing collision failure with reuse would conflate two original issuances."""
    snapshot = snapshot_factory("20260701000001", receipt_date=date(2026, 7, 1))
    disclosure = _disclosure(snapshot.submission_id, receipt_date=snapshot.receipt_date, correction=False)

    first_snapshot = snapshot_factory(
        "20260601000001", receipt_date=date(2026, 6, 1)
    )
    first = create_event(
        _disclosure(
            first_snapshot.submission_id,
            receipt_date=first_snapshot.receipt_date,
            correction=False,
        ),
        first_snapshot,
        EventRegistry(),
    )
    second = create_event(disclosure, snapshot, EventRegistry(events=[first]))
    conflicting_snapshot = snapshot.model_copy(
        update={"submission_id": "20260701999999", "amount_krw": 9_000_000_000}
    )
    conflicting_snapshot = conflicting_snapshot.model_copy(
        update={
            "sources": {
                path: source.model_copy(
                    update={"source_submission_id": conflicting_snapshot.submission_id}
                )
                for path, source in conflicting_snapshot.sources.items()
            }
        }
    )
    conflicting_disclosure = _disclosure(
        conflicting_snapshot.submission_id,
        receipt_date=conflicting_snapshot.receipt_date,
        correction=False,
    )

    with pytest.raises(DeterministicIdCollision):
        create_event(
            conflicting_disclosure,
            conflicting_snapshot,
            EventRegistry(events=[first, second]),
        )


def test_replaying_identical_original_returns_existing_event_unchanged() -> None:
    """Replaying an original submission must not create a suffixed F1 duplicate."""
    existing = _original_event()

    result = match_or_create_event(
        _disclosure(
            existing.original_submission_id,
            receipt_date=existing.snapshot_history[0].receipt_date,
            correction=False,
        ),
        existing.snapshot_history[0],
        EventRegistry(events=[existing]),
    )

    assert result.event is existing
    assert result.reason == "existing_original"


def test_replaying_original_submission_with_changed_canonical_snapshot_is_rejected() -> None:
    """An original ID may be idempotent only for the identical canonical D2 input."""
    existing = _original_event()
    contradictory = existing.snapshot_history[0].model_copy(update={"amount_krw": 1})

    with pytest.raises(DeterministicIdCollision, match="original submission"):
        match_or_create_event(
            _disclosure(
                existing.original_submission_id,
                receipt_date=existing.snapshot_history[0].receipt_date,
                correction=False,
            ),
            contradictory,
            EventRegistry(events=[existing]),
        )


@pytest.mark.parametrize("correction", [False, True])
def test_disclosure_and_snapshot_receipt_dates_must_match(correction: bool) -> None:
    """A forged D2 receipt date must not affect chronology or the F1 window."""
    existing = _original_event()
    submission_id = "20260710000002" if correction else "20260702000001"
    snapshot = snapshot_factory(submission_id, receipt_date=date(2026, 7, 10))

    with pytest.raises(ValueError, match="receipt_date"):
        match_or_create_event(
            _disclosure(
                submission_id,
                receipt_date=date(2026, 7, 9),
                correction=correction,
            ),
            snapshot,
            EventRegistry(events=[existing]),
        )
