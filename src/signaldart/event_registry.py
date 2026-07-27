"""Pure, deterministic D3 event-history transforms for Replay-only SignalDART.

The registry deliberately links corrections only when the available stable CB
keys identify one prior event.  It does not guess original filings from dates,
names, or any external lookup.
"""

from __future__ import annotations

from collections.abc import Collection
from datetime import date

from .schemas import (
    CBEvent,
    CBSubmissionSnapshot,
    CorrectionKind,
    DisclosureSummary,
    EventRegistry,
    EventStatus,
    MatchResult,
    WarningCode,
)


class DeterministicIdCollision(ValueError):
    """A deterministic event ID already identifies another canonical event."""


STABLE_KEYS = ("board_decision_date", "bond_round", "bond_kind")


def _normalized_round(snapshot: CBSubmissionSnapshot) -> str | None:
    if snapshot.bond_round is None:
        return None
    value = " ".join(snapshot.bond_round.split())
    return value or None


def _event_base(snapshot: CBSubmissionSnapshot) -> tuple[str, bool]:
    decision_date = (
        snapshot.board_decision_date.strftime("%Y%m%d")
        if snapshot.board_decision_date is not None
        else "unknown-date"
    )
    round_value = _normalized_round(snapshot)
    normalized_round = round_value if round_value is not None else "unknown-round"
    return (
        f"CB-{snapshot.corp_code}-{decision_date}-{normalized_round}",
        snapshot.board_decision_date is None or round_value is None,
    )


def make_event_id(
    snapshot: CBSubmissionSnapshot,
    original_submission_id: str,
    occupied_ids: Collection[str],
) -> str:
    """Build a replay-stable event ID, refusing an irreducible collision."""
    base, missing_component = _event_base(snapshot)
    suffix = original_submission_id[:8]
    candidate = f"{base}-{suffix}" if missing_component or base in occupied_ids else base
    if candidate in occupied_ids:
        raise DeterministicIdCollision(f"event ID collision: {candidate}")
    return candidate


def create_event(
    disclosure: DisclosureSummary,
    snapshot: CBSubmissionSnapshot,
    occupied_ids: Collection[str],
) -> CBEvent:
    """Create one original D3 event from a version-matched original disclosure."""
    if disclosure.is_correction:
        raise ValueError("only original disclosures can create an event")
    if disclosure.submission_id != snapshot.submission_id:
        raise ValueError("disclosure and snapshot submission_id must match")
    if disclosure.corp_code != snapshot.corp_code:
        raise ValueError("disclosure and snapshot corp_code must match")
    event_id = make_event_id(snapshot, disclosure.submission_id, occupied_ids)
    status = snapshot.status or EventStatus.ACTIVE
    return CBEvent(
        event_id=event_id,
        corp_code=snapshot.corp_code,
        original_submission_id=snapshot.submission_id,
        latest_submission_id=snapshot.submission_id,
        submission_ids=[snapshot.submission_id],
        correction_count=0,
        status=status,
        latest_snapshot=snapshot,
        snapshot_history=[snapshot],
    )


def _is_candidate(snapshot: CBSubmissionSnapshot, candidate: CBEvent) -> bool:
    """Require compatible stable keys with at least one explicit agreement."""
    if candidate.corp_code != snapshot.corp_code:
        return False
    previous = candidate.latest_snapshot
    comparable = [
        key
        for key in STABLE_KEYS
        if getattr(snapshot, key) is not None and getattr(previous, key) is not None
    ]
    if not comparable:
        return False
    return all(getattr(snapshot, key) == getattr(previous, key) for key in comparable)


def _unmatched(reason: str) -> MatchResult:
    return MatchResult(
        matched=False,
        event=None,
        warning_codes=[WarningCode.UNMATCHED_CORRECTION],
        reason=reason,
    )


def match_or_create_event(
    disclosure: DisclosureSummary,
    snapshot: CBSubmissionSnapshot,
    registry: EventRegistry,
) -> MatchResult:
    """Link a correction to exactly one compatible event, or report no match.

    Original filings create a standalone event.  Corrections never create an
    event when their original cannot be proven from version-bound stable keys.
    """
    if disclosure.submission_id != snapshot.submission_id:
        raise ValueError("disclosure and snapshot submission_id must match")
    if disclosure.corp_code != snapshot.corp_code:
        raise ValueError("disclosure and snapshot corp_code must match")
    if not disclosure.is_correction:
        return MatchResult(
            matched=False,
            event=create_event(disclosure, snapshot, [event.event_id for event in registry.events]),
            reason="original_disclosure",
        )
    if disclosure.correction_kind is CorrectionKind.WITHDRAWAL and (
        snapshot.board_decision_date is None and snapshot.bond_round is None
    ):
        return _unmatched("withdrawal lacks distinguishing stable keys")
    if snapshot.board_decision_date is None and snapshot.bond_round is None:
        return _unmatched("correction lacks board decision date and bond round")
    candidates = [event for event in registry.events if _is_candidate(snapshot, event)]
    if len(candidates) != 1:
        return _unmatched("correction does not identify exactly one prior event")
    status = EventStatus.WITHDRAWN if disclosure.correction_kind is CorrectionKind.WITHDRAWAL else None
    return MatchResult(matched=True, event=apply_snapshot(candidates[0], snapshot, status=status))


def apply_snapshot(
    event: CBEvent,
    snapshot: CBSubmissionSnapshot,
    *,
    status: EventStatus | None = None,
) -> CBEvent:
    """Append one later snapshot without mutating, deduplicating submission IDs."""
    if snapshot.corp_code != event.corp_code:
        raise ValueError("snapshot corp_code must match event")
    if snapshot.submission_id in event.submission_ids:
        return event
    previous_key = (event.latest_snapshot.receipt_date, event.latest_snapshot.submission_id)
    incoming_key = (snapshot.receipt_date, snapshot.submission_id)
    if incoming_key <= previous_key:
        raise ValueError("snapshot must be chronologically later than event history")
    event_status = status or snapshot.status or event.status
    history = [*event.snapshot_history, snapshot]
    return event.model_copy(
        update={
            "latest_submission_id": snapshot.submission_id,
            "submission_ids": [*event.submission_ids, snapshot.submission_id],
            "correction_count": event.correction_count + 1,
            "status": event_status,
            "latest_snapshot": snapshot,
            "snapshot_history": history,
        }
    )


def replace_event(registry: EventRegistry, event: CBEvent) -> EventRegistry:
    """Return a revalidated registry with exactly one existing event replaced."""
    indexes = [index for index, current in enumerate(registry.events) if current.event_id == event.event_id]
    if len(indexes) != 1:
        raise ValueError(f"event_id not found in registry: {event.event_id}")
    events = list(registry.events)
    events[indexes[0]] = event
    return EventRegistry(events=events)


def count_cb_events(registry: EventRegistry, corp_code: str, as_of: date) -> int:
    """Count original CB events in the inclusive calendar-day F1 window."""
    earliest = date.fromordinal(as_of.toordinal() - 364)
    return sum(
        event.corp_code == corp_code
        and earliest <= event.snapshot_history[0].receipt_date <= as_of
        for event in registry.events
    )
