"""event_registry.py에 대한 단위 테스트 (docs/spec.md 24 Task 4)."""

from datetime import date

import pytest

from signaldart import event_registry as er
from signaldart.schemas import CBSubmissionSnapshot, DisclosureSummary


def _disclosure(submission_id, corp_code="00126380", is_correction=False, raw_report_name=None):
    return DisclosureSummary(
        submission_id=submission_id,
        corp_code=corp_code,
        corp_name="테스트기업",
        receipt_date="2026-01-01",
        raw_report_name=raw_report_name
        or ("[기재정정]전환사채권발행결정" if is_correction else "전환사채권발행결정"),
        is_correction=is_correction,
    )


def _snapshot(submission_id, corp_code="00126380", board_decision_date="2026-01-01", bond_round="10"):
    return CBSubmissionSnapshot(
        submission_id=submission_id,
        corp_code=corp_code,
        board_decision_date=board_decision_date,
        bond_round=bond_round,
    )


def _apply(registry, submission, snapshot):
    match = er.match_or_create_event(submission, snapshot, registry)
    if match.event_id is not None:
        event = registry.events[match.event_id]
        er.apply_snapshot(event, snapshot, submission, registry)
    return match


def test_original_disclosure_creates_new_event():
    registry = er.EventRegistry()
    submission = _disclosure("1", is_correction=False)
    snapshot = _snapshot("1")

    match = _apply(registry, submission, snapshot)

    assert match.is_new_event is True
    assert match.event_id is not None
    assert registry.events[match.event_id].original_rcept_no == "1"
    assert registry.events[match.event_id].submission_ids == ["1"]


def test_correction_with_matching_board_date_and_bond_round_reuses_event_id():
    registry = er.EventRegistry()
    original_submission = _disclosure("1", is_correction=False)
    original_snapshot = _snapshot("1", board_decision_date="2026-01-01", bond_round="10")
    original_match = _apply(registry, original_submission, original_snapshot)

    correction_submission = _disclosure("2", is_correction=True)
    correction_snapshot = _snapshot("2", board_decision_date="2026-01-01", bond_round="10")
    correction_match = _apply(registry, correction_submission, correction_snapshot)

    assert correction_match.is_new_event is False
    assert correction_match.event_id == original_match.event_id
    assert correction_match.warning_code is None


def test_two_conflicting_candidates_returns_unmatched_correction():
    registry = er.EventRegistry()
    # 사건 A: 회차만 알려짐, 이사회결의일 불명
    event_a_submission = _disclosure("1", is_correction=False)
    event_a_snapshot = _snapshot("1", board_decision_date=None, bond_round="10")
    _apply(registry, event_a_submission, event_a_snapshot)

    # 사건 B: 이사회결의일만 알려짐, 회차 불명
    event_b_submission = _disclosure("2", is_correction=False)
    event_b_snapshot = _snapshot("2", board_decision_date="2026-01-01", bond_round=None)
    _apply(registry, event_b_submission, event_b_snapshot)

    # 두 값 모두 채워진 정정 제출 -> A(회차 일치)와 B(결의일 일치) 둘 다 후보가 됨
    correction_submission = _disclosure("3", is_correction=True)
    correction_snapshot = _snapshot("3", board_decision_date="2026-01-01", bond_round="10")

    match = er.match_or_create_event(correction_submission, correction_snapshot, registry)

    assert match.event_id is None
    assert match.warning_code == "UNMATCHED_CORRECTION"


def test_unmatched_correction_when_no_original_event_exists():
    registry = er.EventRegistry()
    correction_submission = _disclosure("1", is_correction=True)
    correction_snapshot = _snapshot("1", board_decision_date="2026-01-01", bond_round="10")

    match = er.match_or_create_event(correction_submission, correction_snapshot, registry)

    assert match.event_id is None
    assert match.warning_code == "UNMATCHED_CORRECTION"


def test_unmatched_correction_when_both_stable_fields_missing():
    registry = er.EventRegistry()
    original_submission = _disclosure("1", is_correction=False)
    original_snapshot = _snapshot("1", board_decision_date="2026-01-01", bond_round="10")
    _apply(registry, original_submission, original_snapshot)

    correction_submission = _disclosure("2", is_correction=True)
    correction_snapshot = _snapshot("2", board_decision_date=None, bond_round=None)

    match = er.match_or_create_event(correction_submission, correction_snapshot, registry)

    assert match.event_id is None
    assert match.warning_code == "UNMATCHED_CORRECTION"


def test_two_corrections_keep_single_event_with_correction_count_two():
    registry = er.EventRegistry()
    original_submission = _disclosure("1", is_correction=False)
    original_snapshot = _snapshot("1", board_decision_date="2026-01-01", bond_round="10")
    original_match = _apply(registry, original_submission, original_snapshot)

    for submission_id in ("2", "3"):
        correction_submission = _disclosure(submission_id, is_correction=True)
        correction_snapshot = _snapshot(
            submission_id, board_decision_date="2026-01-01", bond_round="10"
        )
        _apply(registry, correction_submission, correction_snapshot)

    assert len(registry.events) == 1
    event = registry.events[original_match.event_id]
    assert event.correction_count == 2
    assert event.submission_ids == ["1", "2", "3"]
    assert event.latest_rcept_no == "3"
    assert registry.snapshot_history[event.event_id][0].submission_id == "1"
    assert registry.snapshot_history[event.event_id][-1].submission_id == "3"


def test_reprocessing_same_rcept_no_causes_no_change():
    registry = er.EventRegistry()
    submission = _disclosure("1", is_correction=False)
    snapshot = _snapshot("1")
    first_match = _apply(registry, submission, snapshot)

    second_match = er.match_or_create_event(submission, snapshot, registry)

    assert second_match.already_processed is True
    assert second_match.event_id == first_match.event_id
    event = registry.events[first_match.event_id]
    assert event.submission_ids == ["1"]
    assert event.correction_count == 0


def test_withdrawal_report_sets_event_status():
    registry = er.EventRegistry()
    original_submission = _disclosure("1", is_correction=False)
    original_snapshot = _snapshot("1", board_decision_date="2026-01-01", bond_round="10")
    original_match = _apply(registry, original_submission, original_snapshot)

    withdrawal_submission = _disclosure(
        "2", is_correction=True, raw_report_name="[철회]전환사채권발행결정"
    )
    withdrawal_snapshot = _snapshot("2", board_decision_date="2026-01-01", bond_round="10")
    _apply(registry, withdrawal_submission, withdrawal_snapshot)

    assert registry.events[original_match.event_id].status == "WITHDRAWN"


def test_count_cb_events_excludes_events_outside_window_and_other_companies():
    registry = er.EventRegistry()

    recent_submission = _disclosure("1", corp_code="A")
    recent_snapshot = _snapshot("1", corp_code="A", board_decision_date="2026-01-01")
    _apply(registry, recent_submission, recent_snapshot)

    old_submission = _disclosure("2", corp_code="A")
    old_snapshot = _snapshot("2", corp_code="A", board_decision_date="2024-01-01")
    _apply(registry, old_submission, old_snapshot)

    other_company_submission = _disclosure("3", corp_code="B")
    other_company_snapshot = _snapshot("3", corp_code="B", board_decision_date="2026-01-02")
    _apply(registry, other_company_submission, other_company_snapshot)

    count = er.count_cb_events("A", date(2026, 7, 28), registry, days=365)

    assert count == 1


def test_count_cb_events_does_not_double_count_corrections():
    registry = er.EventRegistry()
    original_submission = _disclosure("1", corp_code="A")
    original_snapshot = _snapshot("1", corp_code="A", board_decision_date="2026-01-01", bond_round="10")
    _apply(registry, original_submission, original_snapshot)

    correction_submission = _disclosure("2", corp_code="A", is_correction=True)
    correction_snapshot = _snapshot(
        "2", corp_code="A", board_decision_date="2026-01-01", bond_round="10"
    )
    _apply(registry, correction_submission, correction_snapshot)

    count = er.count_cb_events("A", date(2026, 7, 28), registry, days=365)

    assert count == 1
