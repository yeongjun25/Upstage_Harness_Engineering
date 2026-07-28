from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from signaldart.schemas import (
    CBEvent,
    CBSubmissionSnapshot,
    ConflictCandidate,
    EventStatus,
    EventRegistry,
    ReplayState,
    SourceLocation,
    StructuredDocumentConflict,
    WarningCode,
)
from signaldart.state_store import (
    ReplayStateStore,
    StateCommitError,
    StateRecoveryError,
    StateValidationError,
)
from tests.factories import event_factory


CONFIG_HASH = "a" * 64
MANIFEST_HASH = "b" * 64


def _state(
    case_id: str,
    *,
    stage: str = "T1",
    processed_submission_ids: list[str] | None = None,
    run_id: str = "run-001",
) -> ReplayState:
    return ReplayState(
        case_id=case_id,
        last_completed_stage=stage,
        last_successful_run_at=datetime(2026, 7, 28, 1, 2, 3, tzinfo=UTC),
        processed_submission_ids=processed_submission_ids
        or ["20260710000001", "20260710000002"],
        config_hash=CONFIG_HASH,
        manifest_hash=MANIFEST_HASH,
        last_run_id=run_id,
    )


def _registry(*, event_id: str = "evt-001", correction_count: int = 1) -> EventRegistry:
    return EventRegistry(
        events=[
            event_factory(
                event_id=event_id,
                correction_count=correction_count,
            )
        ]
    )


def _event_with_appended_snapshot(
    event: CBEvent,
    prior: CBSubmissionSnapshot,
) -> CBEvent:
    appended = event_factory(correction_count=1).snapshot_history[-1]
    return CBEvent.model_validate(
        event.model_copy(
            update={
                "latest_submission_id": appended.submission_id,
                "submission_ids": (
                    prior.submission_id,
                    appended.submission_id,
                ),
                "correction_count": 1,
                "status": appended.status,
                "latest_snapshot": appended,
                "snapshot_history": (prior, appended),
            }
        ).model_dump(mode="python")
    )


def _without_payment_date(
    snapshot: CBSubmissionSnapshot,
) -> CBSubmissionSnapshot:
    presence = dict(snapshot.field_presence)
    sources = dict(snapshot.sources)
    presence["payment_date"] = False
    sources.pop("payment_date")
    return CBSubmissionSnapshot.model_validate(
        snapshot.model_copy(
            update={
                "payment_date": None,
                "field_presence": presence,
                "sources": sources,
            }
        ).model_dump(mode="python")
    )


def test_commit_and_load_bind_state_to_canonical_registry_bytes(tmp_path: Path) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")

    committed = store.commit("case-a", _state("case-a"), _registry())
    loaded_state, loaded_registry = store.load("case-a")

    case_root = tmp_path / "state" / "replay" / "case-a"
    assert sorted(path.name for path in case_root.iterdir()) == [
        "agent_state.json",
        "events.jsonl",
    ]
    assert committed == loaded_state
    assert loaded_registry == _registry()
    assert loaded_state.event_registry_path == "events.jsonl"
    assert loaded_state.event_registry_sha256 is not None
    assert len(loaded_state.event_registry_sha256) == 64
    assert json.loads((case_root / "agent_state.json").read_text("utf-8"))[
        "event_registry_sha256"
    ] == loaded_state.event_registry_sha256


def test_commit_allows_new_correction_to_fill_only_its_immediate_predecessor(
    tmp_path: Path,
) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")
    original = event_factory(correction_count=0)
    absent_prior = _without_payment_date(original.latest_snapshot)
    original = CBEvent.model_validate(
        original.model_copy(
            update={
                "latest_snapshot": absent_prior,
                "snapshot_history": (absent_prior,),
            }
        ).model_dump(mode="python")
    )
    initial = store.commit(
        "case-a",
        _state(
            "case-a",
            processed_submission_ids=[original.original_submission_id],
        ),
        EventRegistry(events=[original]),
    )
    source = SourceLocation(
        source_type="document_ai",
        source_submission_id="20260710000002",
        page=2,
    )
    presence = dict(absent_prior.field_presence)
    sources = dict(absent_prior.sources)
    raw_values = dict(absent_prior.raw_values)
    presence["payment_date"] = True
    sources["payment_date"] = source
    raw_values["payment_date"] = "2026-09-01"
    enriched_prior = CBSubmissionSnapshot.model_validate(
        absent_prior.model_copy(
            update={
                "payment_date": date(2026, 9, 1),
                "field_presence": presence,
                "sources": sources,
                "raw_values": raw_values,
            }
        ).model_dump(mode="python")
    )
    candidate = _event_with_appended_snapshot(original, enriched_prior)

    store.commit(
        "case-a",
        _state("case-a", stage="T2", run_id="run-t2"),
        EventRegistry(events=[candidate]),
        expected_state=initial,
    )

    _, registry = store.load("case-a")
    assert registry.events[0].snapshot_history[0].payment_date == date(
        2026, 9, 1
    )


def test_commit_rejects_document_prefix_source_without_page_or_section(
    tmp_path: Path,
) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")
    original = event_factory(correction_count=0)
    absent_prior = _without_payment_date(original.latest_snapshot)
    original = CBEvent.model_validate(
        original.model_copy(
            update={
                "latest_snapshot": absent_prior,
                "snapshot_history": (absent_prior,),
            }
        ).model_dump(mode="python")
    )
    initial = store.commit(
        "case-a",
        _state(
            "case-a",
            processed_submission_ids=[original.original_submission_id],
        ),
        EventRegistry(events=[original]),
    )
    presence = dict(absent_prior.field_presence)
    sources = dict(absent_prior.sources)
    raw_values = dict(absent_prior.raw_values)
    presence["payment_date"] = True
    sources["payment_date"] = SourceLocation(
        source_type="document_ai",
        source_submission_id="20260710000002",
        source_path="synthetic-only.json",
    )
    raw_values["payment_date"] = "2026-09-01"
    rewritten = CBSubmissionSnapshot.model_validate(
        absent_prior.model_copy(
            update={
                "payment_date": date(2026, 9, 1),
                "field_presence": presence,
                "sources": sources,
                "raw_values": raw_values,
            }
        ).model_dump(mode="python")
    )

    with pytest.raises(StateCommitError, match="rewrite committed history"):
        store.commit(
            "case-a",
            _state("case-a", stage="T2", run_id="run-t2"),
            EventRegistry(
                events=[
                    _event_with_appended_snapshot(original, rewritten)
                ]
            ),
            expected_state=initial,
        )


def test_commit_rejects_document_source_submission_not_marked_processed(
    tmp_path: Path,
) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")
    original = event_factory(correction_count=0)
    absent_prior = _without_payment_date(original.latest_snapshot)
    original = CBEvent.model_validate(
        original.model_copy(
            update={
                "latest_snapshot": absent_prior,
                "snapshot_history": (absent_prior,),
            }
        ).model_dump(mode="python")
    )
    initial = store.commit(
        "case-a",
        _state(
            "case-a",
            processed_submission_ids=[original.original_submission_id],
        ),
        EventRegistry(events=[original]),
    )
    presence = dict(absent_prior.field_presence)
    sources = dict(absent_prior.sources)
    raw_values = dict(absent_prior.raw_values)
    presence["payment_date"] = True
    sources["payment_date"] = SourceLocation(
        source_type="document_ai",
        source_submission_id="20260710000002",
        page=2,
    )
    raw_values["payment_date"] = "2026-09-01"
    enriched_prior = CBSubmissionSnapshot.model_validate(
        absent_prior.model_copy(
            update={
                "payment_date": date(2026, 9, 1),
                "field_presence": presence,
                "sources": sources,
                "raw_values": raw_values,
            }
        ).model_dump(mode="python")
    )
    candidate = _event_with_appended_snapshot(original, enriched_prior)

    with pytest.raises(
        StateCommitError,
        match="registry submissions must be processed",
    ):
        store.commit(
            "case-a",
            _state(
                "case-a",
                stage="T2",
                processed_submission_ids=[original.original_submission_id],
                run_id="run-t2",
            ),
            EventRegistry(events=[candidate]),
            expected_state=initial,
        )


def test_commit_allows_new_correction_to_quarantine_immediate_prior_conflict(
    tmp_path: Path,
) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")
    original = event_factory(correction_count=0)
    initial = store.commit(
        "case-a",
        _state(
            "case-a",
            processed_submission_ids=[original.original_submission_id],
        ),
        EventRegistry(events=[original]),
    )
    prior = original.latest_snapshot
    structured_source = prior.sources["payment_date"]
    document_source = SourceLocation(
        source_type="document_ai",
        source_submission_id="20260710000002",
        page=2,
    )
    sources = dict(prior.sources)
    sources.pop("payment_date")
    quarantined_prior = CBSubmissionSnapshot.model_validate(
        prior.model_copy(
            update={
                "payment_date": None,
                "sources": sources,
                "conflicts": [
                    StructuredDocumentConflict(
                        field_path="payment_date",
                        structured_candidate=ConflictCandidate(
                            value="2026-07-20",
                            source=structured_source,
                        ),
                        document_candidate=ConflictCandidate(
                            value="2026-09-01",
                            source=document_source,
                        ),
                    )
                ],
                "warning_codes": [
                    WarningCode.STRUCTURED_DOCUMENT_CONFLICT
                ],
            }
        ).model_dump(mode="python")
    )
    candidate = _event_with_appended_snapshot(original, quarantined_prior)

    store.commit(
        "case-a",
        _state("case-a", stage="T2", run_id="run-t2"),
        EventRegistry(events=[candidate]),
        expected_state=initial,
    )

    _, registry = store.load("case-a")
    prior_after_commit = registry.events[0].snapshot_history[0]
    assert prior_after_commit.payment_date is None
    assert [item.field_path for item in prior_after_commit.conflicts] == [
        "payment_date"
    ]


@pytest.mark.parametrize("append_correction", [False, True])
def test_commit_rejects_arbitrary_committed_prefix_rewrite(
    tmp_path: Path,
    append_correction: bool,
) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")
    original = event_factory(correction_count=0)
    initial = store.commit(
        "case-a",
        _state(
            "case-a",
            processed_submission_ids=[original.original_submission_id],
        ),
        EventRegistry(events=[original]),
    )
    rewritten = CBSubmissionSnapshot.model_validate(
        original.latest_snapshot.model_copy(
            update={"payment_date": date(2026, 12, 31)}
        ).model_dump(mode="python")
    )
    if append_correction:
        candidate_event = _event_with_appended_snapshot(
            original,
            rewritten,
        )
        candidate_state = _state(
            "case-a",
            stage="T2",
            run_id="run-t2",
        )
    else:
        candidate_event = CBEvent.model_validate(
            original.model_copy(
                update={
                    "latest_snapshot": rewritten,
                    "snapshot_history": (rewritten,),
                }
            ).model_dump(mode="python")
        )
        candidate_state = _state(
            "case-a",
            stage="T2",
            processed_submission_ids=[original.original_submission_id],
            run_id="run-t2",
        )

    with pytest.raises(StateCommitError, match="rewrite committed history"):
        store.commit(
            "case-a",
            candidate_state,
            EventRegistry(events=[candidate_event]),
            expected_state=initial,
        )


def test_commit_rejects_event_status_rewrite_without_new_snapshot(
    tmp_path: Path,
) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")
    original = event_factory(correction_count=0)
    snapshot = original.latest_snapshot
    presence = dict(snapshot.field_presence)
    sources = dict(snapshot.sources)
    presence["status"] = False
    sources.pop("status")
    snapshot = CBSubmissionSnapshot.model_validate(
        snapshot.model_copy(
            update={
                "status": None,
                "field_presence": presence,
                "sources": sources,
            }
        ).model_dump(mode="python")
    )
    original = CBEvent.model_validate(
        original.model_copy(
            update={
                "latest_snapshot": snapshot,
                "snapshot_history": (snapshot,),
            }
        ).model_dump(mode="python")
    )
    initial = store.commit(
        "case-a",
        _state(
            "case-a",
            processed_submission_ids=[original.original_submission_id],
        ),
        EventRegistry(events=[original]),
    )
    rewritten = CBEvent.model_validate(
        original.model_copy(
            update={"status": EventStatus.WITHDRAWN}
        ).model_dump(mode="python")
    )

    with pytest.raises(StateCommitError, match="rewrite committed history"):
        store.commit(
            "case-a",
            _state(
                "case-a",
                stage="T2",
                processed_submission_ids=[original.original_submission_id],
                run_id="run-t2",
            ),
            EventRegistry(events=[rewritten]),
            expected_state=initial,
        )


def test_commit_rejects_any_appended_registry_version_not_processed(
    tmp_path: Path,
) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")
    original = event_factory(correction_count=0)
    initial = store.commit(
        "case-a",
        _state(
            "case-a",
            processed_submission_ids=[original.original_submission_id],
        ),
        EventRegistry(events=[original]),
    )
    candidate = event_factory(correction_count=2)

    with pytest.raises(
        StateCommitError,
        match="registry submissions must be processed",
    ):
        store.commit(
            "case-a",
            _state(
                "case-a",
                stage="T2",
                processed_submission_ids=[
                    "20260710000001",
                    "20260710000002",
                ],
                run_id="run-t2",
            ),
            EventRegistry(events=[candidate]),
            expected_state=initial,
        )


@pytest.mark.parametrize(
    "case_id",
    [
        "",
        ".",
        "..",
        "nested/case",
        r"nested\case",
        " case",
        "case ",
        "case:one",
        "CON",
    ],
)
def test_case_id_must_be_one_safe_cross_platform_path_segment(
    tmp_path: Path, case_id: str
) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")

    with pytest.raises(StateValidationError):
        store.load(case_id)
    with pytest.raises(StateValidationError):
        store.reset(case_id)


def test_cases_are_isolated_under_the_replay_state_root(tmp_path: Path) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")
    state_a = store.commit("case-a", _state("case-a"), _registry(event_id="evt-a"))
    state_b = store.commit("case-b", _state("case-b"), _registry(event_id="evt-b"))

    loaded_a, registry_a = store.load("case-a")
    loaded_b, registry_b = store.load("case-b")

    assert loaded_a == state_a
    assert loaded_b == state_b
    assert registry_a.events[0].event_id == "evt-a"
    assert registry_b.events[0].event_id == "evt-b"


@pytest.mark.parametrize(
    "mutation",
    [
        {"case_id": "another-case"},
        {"last_completed_stage": None},
        {"last_successful_run_at": None},
        {"last_successful_run_at": datetime(2026, 7, 28, 1, 2, 3)},
        {"config_hash": None},
        {"config_hash": "not-a-sha256"},
        {"manifest_hash": None},
        {"manifest_hash": "A" * 64},
        {"last_run_id": None},
        {"last_run_id": "  "},
        {"event_registry_path": "../events.jsonl"},
        {"event_registry_sha256": "c" * 64},
    ],
)
def test_commit_rejects_incomplete_or_inconsistent_state(
    tmp_path: Path, mutation: dict[str, object]
) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")
    candidate = _state("case-a").model_copy(update=mutation)

    with pytest.raises(StateValidationError):
        store.commit("case-a", candidate, _registry())

    assert not (tmp_path / "state" / "replay" / "case-a").exists()


def test_commit_rejects_duplicate_processed_submission_ids(tmp_path: Path) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")
    candidate = _state(
        "case-a",
        processed_submission_ids=["20260710000001", "20260710000001"],
    )

    with pytest.raises(StateValidationError, match="duplicate"):
        store.commit("case-a", candidate, _registry())


def test_commit_canonicalizes_processed_ids_without_mutating_input(tmp_path: Path) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")
    candidate = _state(
        "case-a",
        processed_submission_ids=["20260710000002", "20260710000001"],
    )

    committed = store.commit("case-a", candidate, _registry())

    assert committed.processed_submission_ids == [
        "20260710000001",
        "20260710000002",
    ]
    assert candidate.processed_submission_ids == [
        "20260710000002",
        "20260710000001",
    ]


def test_agent_state_is_replaced_only_after_registry_is_durable(tmp_path: Path) -> None:
    observations: dict[str, str | None] = {}
    state_path = tmp_path / "state" / "replay" / "case-a" / "agent_state.json"
    registry_path = tmp_path / "state" / "replay" / "case-a" / "events.jsonl"

    def observe(point: str) -> None:
        if point == "before_state_replace":
            observations["state"] = (
                state_path.read_text("utf-8") if state_path.exists() else None
            )
            observations["registry"] = registry_path.read_text("utf-8")

    store = ReplayStateStore(
        tmp_path / "state" / "replay",
        fault_injector=observe,
    )
    committed = store.commit("case-a", _state("case-a"), _registry())

    assert observations["state"] is None
    assert observations["registry"]
    assert committed.event_registry_sha256 in state_path.read_text("utf-8")


def test_synchronous_commit_failure_restores_old_authoritative_registry(
    tmp_path: Path,
) -> None:
    root = tmp_path / "state" / "replay"
    initial_store = ReplayStateStore(root)
    initial_state = initial_store.commit(
        "case-a",
        _state("case-a", stage="T1", run_id="run-001"),
        _registry(correction_count=0),
    )
    initial_registry_bytes = (
        root / "case-a" / "events.jsonl"
    ).read_bytes()

    def fail(point: str) -> None:
        if point == "before_state_replace":
            raise RuntimeError("simulated synchronous failure")

    failing_store = ReplayStateStore(root, fault_injector=fail)
    with pytest.raises(StateCommitError, match="simulated synchronous failure"):
        failing_store.commit(
            "case-a",
            _state(
                "case-a",
                stage="T2",
                run_id="run-002",
                processed_submission_ids=[
                    "20260710000001",
                    "20260710000002",
                    "20260710000003",
                ],
            ),
            _registry(correction_count=2),
        )

    loaded_state, loaded_registry = ReplayStateStore(root).load("case-a")
    assert loaded_state == initial_state
    assert loaded_registry == _registry(correction_count=0)
    assert (root / "case-a" / "events.jsonl").read_bytes() == initial_registry_bytes


@pytest.mark.parametrize("has_prior_commit", [False, True])
def test_registry_post_rename_verification_failure_recovers_authority(
    tmp_path: Path,
    has_prior_commit: bool,
) -> None:
    root = tmp_path / "state" / "replay"
    expected_state = ReplayState(case_id="case-a")
    expected_registry = EventRegistry()
    if has_prior_commit:
        expected_registry = _registry(correction_count=0)
        expected_state = ReplayStateStore(root).commit(
            "case-a",
            _state("case-a", stage="T1", run_id="run-001"),
            expected_registry,
        )

    class PostRenameFailureStore(ReplayStateStore):
        def _replace(self, source: Path, destination: Path) -> None:
            super()._replace(source, destination)
            if source.name == "events.next.jsonl":
                raise StateCommitError(
                    "injected registry post-rename verification failure"
                )

    with pytest.raises(StateCommitError, match="post-rename"):
        PostRenameFailureStore(root).commit(
            "case-a",
            _state(
                "case-a",
                stage="T2" if has_prior_commit else "T1",
                run_id="run-002",
                processed_submission_ids=(
                    [
                        "20260710000001",
                        "20260710000002",
                        "20260710000003",
                    ]
                    if has_prior_commit
                    else ["20260710000001"]
                ),
            ),
            _registry(correction_count=2 if has_prior_commit else 0),
        )

    loaded_state, loaded_registry = ReplayStateStore(root).load("case-a")
    assert loaded_state == expected_state
    assert loaded_registry == expected_registry


def test_state_marker_post_rename_verification_failure_acknowledges_commit(
    tmp_path: Path,
) -> None:
    root = tmp_path / "state" / "replay"

    class PostRenameFailureStore(ReplayStateStore):
        def _replace(self, source: Path, destination: Path) -> None:
            super()._replace(source, destination)
            if source.name == "agent_state.next.json":
                raise StateCommitError(
                    "injected marker post-rename verification failure"
                )

    store = PostRenameFailureStore(root)
    committed = store.commit(
        "case-a",
        _state(
            "case-a",
            stage="T1",
            run_id="run-001",
            processed_submission_ids=["20260710000001"],
        ),
        _registry(correction_count=0),
    )

    loaded_state, loaded_registry = ReplayStateStore(root).load("case-a")
    assert loaded_state == committed
    assert loaded_registry == _registry(correction_count=0)


def test_load_recovers_previous_registry_after_process_crash(tmp_path: Path) -> None:
    class SimulatedCrash(BaseException):
        pass

    root = tmp_path / "state" / "replay"
    initial_store = ReplayStateStore(root)
    initial_state = initial_store.commit(
        "case-a",
        _state("case-a", stage="T1", run_id="run-001"),
        _registry(correction_count=0),
    )

    def crash(point: str) -> None:
        if point == "before_state_replace":
            raise SimulatedCrash

    with pytest.raises(SimulatedCrash):
        ReplayStateStore(root, fault_injector=crash).commit(
            "case-a",
            _state(
                "case-a",
                stage="T2",
                run_id="run-002",
                processed_submission_ids=[
                    "20260710000001",
                    "20260710000002",
                    "20260710000003",
                ],
            ),
            _registry(correction_count=2),
        )

    recovered_state, recovered_registry = ReplayStateStore(root).load("case-a")
    assert recovered_state == initial_state
    assert recovered_registry == _registry(correction_count=0)
    assert sorted(
        path.name for path in (root / "case-a").iterdir()
    ) == ["agent_state.json", "events.jsonl"]


def test_first_interrupted_commit_recovers_to_empty_state(tmp_path: Path) -> None:
    class SimulatedCrash(BaseException):
        pass

    root = tmp_path / "state" / "replay"

    def crash(point: str) -> None:
        if point == "before_state_replace":
            raise SimulatedCrash

    with pytest.raises(SimulatedCrash):
        ReplayStateStore(root, fault_injector=crash).commit(
            "case-a",
            _state("case-a"),
            _registry(correction_count=0),
        )

    recovered_state, recovered_registry = ReplayStateStore(root).load("case-a")
    assert recovered_state == ReplayState(case_id="case-a")
    assert recovered_registry == EventRegistry()
    case_root = root / "case-a"
    assert not case_root.exists() or not list(case_root.iterdir())


def test_load_hard_fails_when_no_registry_matches_committed_hash(
    tmp_path: Path,
) -> None:
    root = tmp_path / "state" / "replay"
    ReplayStateStore(root).commit("case-a", _state("case-a"), _registry())
    registry_path = root / "case-a" / "events.jsonl"
    registry_path.write_text('{"corrupted":true}\n', encoding="utf-8")

    with pytest.raises(StateRecoveryError, match="committed registry"):
        ReplayStateStore(root).load("case-a")


def test_load_rejects_duplicate_json_keys_in_state_marker(tmp_path: Path) -> None:
    case_root = tmp_path / "state" / "replay" / "case-a"
    case_root.mkdir(parents=True)
    (case_root / "agent_state.json").write_text(
        '{"schema_version":"1.0","schema_version":"1.0","case_id":"case-a"}',
        encoding="utf-8",
    )
    (case_root / "events.jsonl").write_bytes(b"")

    with pytest.raises(StateRecoveryError, match="agent_state"):
        ReplayStateStore(tmp_path / "state" / "replay").load("case-a")


def test_reset_deletes_only_validated_case_state_and_preserves_caches_and_fixtures(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state" / "replay"
    store = ReplayStateStore(state_root)
    store.commit("case-a", _state("case-a"), _registry())
    store.commit("case-b", _state("case-b"), _registry(event_id="evt-b"))
    writable_cache = tmp_path / "state" / "cache" / "seed.json"
    writable_cache.parent.mkdir(parents=True)
    writable_cache.write_text("cache", encoding="utf-8")
    fixture = tmp_path / "replay" / "cases" / "case-a" / "ai_cache" / "seed.json"
    fixture.parent.mkdir(parents=True)
    fixture.write_text("fixture", encoding="utf-8")

    store.reset("case-a")

    empty_state, empty_registry = store.load("case-a")
    assert empty_state == ReplayState(case_id="case-a")
    assert empty_registry == EventRegistry()
    assert (state_root / "case-b" / "agent_state.json").is_file()
    assert writable_cache.read_text("utf-8") == "cache"
    assert fixture.read_text("utf-8") == "fixture"


def test_reset_preserves_unknown_files_inside_case_directory(tmp_path: Path) -> None:
    state_root = tmp_path / "state" / "replay"
    store = ReplayStateStore(state_root)
    store.commit("case-a", _state("case-a"), _registry())
    sentinel = state_root / "case-a" / "owned-by-user.txt"
    sentinel.write_text("keep", encoding="utf-8")

    store.reset("case-a")

    assert sentinel.read_text("utf-8") == "keep"
    assert not (state_root / "case-a" / "agent_state.json").exists()
    assert not (state_root / "case-a" / "events.jsonl").exists()


def test_reset_propagates_authoritative_unlink_failure_and_preserves_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "state" / "replay"
    store = ReplayStateStore(state_root)
    committed = store.commit("case-a", _state("case-a"), _registry())
    original_unlink = Path.unlink

    def deny_state_marker(path: Path, *args: object, **kwargs: object) -> None:
        if path.name == "agent_state.json":
            raise PermissionError("marker is protected")
        original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "unlink", deny_state_marker)
        with pytest.raises(StateValidationError, match="agent_state"):
            store.reset("case-a")

    loaded, registry = store.load("case-a")
    assert loaded == committed
    assert registry == _registry()


def test_reset_never_leaves_partial_state_when_registry_unlink_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "state" / "replay"
    store = ReplayStateStore(state_root)
    committed = store.commit("case-a", _state("case-a"), _registry())
    original_unlink = Path.unlink

    def deny_registry(path: Path, *args: object, **kwargs: object) -> None:
        if path.name == "events.jsonl":
            raise PermissionError("registry is protected")
        original_unlink(path, *args, **kwargs)

    reset_failed = False
    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "unlink", deny_registry)
        try:
            store.reset("case-a")
        except StateValidationError:
            reset_failed = True

    loaded, registry = store.load("case-a")
    if reset_failed:
        assert loaded == committed
        assert registry == _registry()
    else:
        assert loaded == ReplayState(case_id="case-a")
        assert registry == EventRegistry()


@pytest.mark.parametrize(
    "protected_backup",
    ("agent_state.reset.json", "events.reset.jsonl"),
)
def test_committed_reset_recovers_when_one_backup_cleanup_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    protected_backup: str,
) -> None:
    state_root = tmp_path / "state" / "replay"
    store = ReplayStateStore(state_root)
    store.commit("case-a", _state("case-a"), _registry())
    original_unlink = Path.unlink

    def deny_one_backup(path: Path, *args: object, **kwargs: object) -> None:
        if path.name == protected_backup:
            raise PermissionError("reset backup is protected")
        original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "unlink", deny_one_backup)
        store.reset("case-a")

    loaded, registry = store.load("case-a")
    assert loaded == ReplayState(case_id="case-a")
    assert registry == EventRegistry()


def test_first_commit_rollback_retains_recoverable_state_when_unlink_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "state" / "replay"

    def fail_before_marker(point: str) -> None:
        if point == "before_state_replace":
            raise RuntimeError("injected marker failure")

    original_unlink = Path.unlink

    def deny_registry(path: Path, *args: object, **kwargs: object) -> None:
        if path.name == "events.jsonl":
            raise PermissionError("registry is protected")
        original_unlink(path, *args, **kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(Path, "unlink", deny_registry)
        with pytest.raises(StateCommitError, match="rollback failed"):
            ReplayStateStore(
                state_root,
                fault_injector=fail_before_marker,
            ).commit("case-a", _state("case-a"), _registry())

    recovered_state, recovered_registry = ReplayStateStore(state_root).load(
        "case-a"
    )
    assert recovered_state == ReplayState(case_id="case-a")
    assert recovered_registry == EventRegistry()


def test_state_temp_writer_refuses_existing_hardlink_without_touching_target(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state" / "replay"
    external = tmp_path / "external.txt"
    external.write_bytes(b"do not overwrite")

    class HardlinkAttackStore(ReplayStateStore):
        attacked = False

        def _write_fsynced(self, path: Path, payload: bytes) -> None:
            if path.name == "events.next.jsonl" and not self.attacked:
                self.attacked = True
                os.link(external, path)
            super()._write_fsynced(path, payload)

    with pytest.raises(StateCommitError, match="overwrite|temp"):
        HardlinkAttackStore(state_root).commit(
            "case-a",
            _state("case-a"),
            _registry(),
        )

    assert external.read_bytes() == b"do not overwrite"
    state, registry = ReplayStateStore(state_root).load("case-a")
    assert state == ReplayState(case_id="case-a")
    assert registry == EventRegistry()


def test_state_replace_never_acknowledges_a_source_name_swap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state_root = tmp_path / "state" / "replay"
    external = tmp_path / "attacker-registry.jsonl"
    external.write_bytes(b'{"attacker":true}\n')
    original_replace = os.replace
    attacked = False

    def swap_before_replace(
        source: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        destination: str | bytes | os.PathLike[str] | os.PathLike[bytes],
    ) -> None:
        nonlocal attacked
        source_path = Path(source)
        if source_path.name == "events.next.jsonl" and not attacked:
            attacked = True
            source_path.unlink()
            os.link(external, source_path)
        original_replace(source, destination)

    committed: ReplayState | None = None
    commit_failed = False
    with monkeypatch.context() as scoped:
        scoped.setattr(os, "replace", swap_before_replace)
        try:
            committed = ReplayStateStore(state_root).commit(
                "case-a",
                _state("case-a"),
                _registry(),
            )
        except StateCommitError:
            commit_failed = True

    assert external.read_bytes() == b'{"attacker":true}\n'
    state, registry = ReplayStateStore(state_root).load("case-a")
    if commit_failed:
        assert state == ReplayState(case_id="case-a")
        assert registry == EventRegistry()
    else:
        assert state == committed
        assert registry == _registry()


def test_state_temp_writer_refuses_dangling_symlink_without_creating_target(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state" / "replay"
    external = tmp_path / "missing-external.txt"

    class SymlinkAttackStore(ReplayStateStore):
        attacked = False

        def _write_fsynced(self, path: Path, payload: bytes) -> None:
            if path.name == "events.next.jsonl" and not self.attacked:
                self.attacked = True
                try:
                    path.symlink_to(external)
                except OSError as exc:
                    pytest.skip(f"symlink unavailable: {exc}")
            super()._write_fsynced(path, payload)

    with pytest.raises(StateCommitError, match="overwrite|temp"):
        SymlinkAttackStore(state_root).commit(
            "case-a",
            _state("case-a"),
            _registry(),
        )

    assert not external.exists()


def test_same_case_concurrent_stale_commits_cannot_both_succeed(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state" / "replay"
    writer_a_paused = threading.Event()
    release_writer_a = threading.Event()
    writer_b_started = threading.Event()
    writer_b_done = threading.Event()
    outcomes: dict[str, object] = {}

    def pause_writer_a(point: str) -> None:
        if point == "after_events_next":
            writer_a_paused.set()
            assert release_writer_a.wait(timeout=10)

    def write_a() -> None:
        try:
            outcomes["a"] = ReplayStateStore(
                state_root,
                fault_injector=pause_writer_a,
            ).commit(
                "case-a",
                _state(
                    "case-a",
                    processed_submission_ids=[
                        "20260710000001",
                        "20260710000002",
                    ],
                    run_id="run-a",
                ),
                _registry(event_id="evt-a"),
            )
        except Exception as exc:  # pragma: no cover - asserted below
            outcomes["a"] = exc

    def write_b() -> None:
        writer_b_started.set()
        try:
            outcomes["b"] = ReplayStateStore(state_root).commit(
                "case-a",
                _state(
                    "case-a",
                    processed_submission_ids=[
                        "20260710000001",
                        "20260710000002",
                    ],
                    run_id="run-b",
                ),
                _registry(event_id="evt-b"),
            )
        except Exception as exc:
            outcomes["b"] = exc
        finally:
            writer_b_done.set()

    thread_a = threading.Thread(target=write_a)
    thread_b = threading.Thread(target=write_b)
    thread_a.start()
    assert writer_a_paused.wait(timeout=10)
    thread_b.start()
    assert writer_b_started.wait(timeout=10)
    assert not writer_b_done.wait(timeout=0.2)
    release_writer_a.set()
    thread_a.join(timeout=10)
    thread_b.join(timeout=10)

    assert not thread_a.is_alive()
    assert not thread_b.is_alive()
    assert isinstance(outcomes["a"], ReplayState)
    assert isinstance(outcomes["b"], StateCommitError)
    state, registry = ReplayStateStore(state_root).load("case-a")
    assert state.last_run_id == "run-a"
    assert state.processed_submission_ids == [
        "20260710000001",
        "20260710000002",
    ]
    assert [event.event_id for event in registry.events] == ["evt-a"]


def test_cross_process_run_lock_waits_beyond_msvcrt_retry_window(
    tmp_path: Path,
) -> None:
    state_root = tmp_path / "state" / "replay"
    acquired_marker = tmp_path / "child-acquired"
    child_script = (
        "from pathlib import Path\n"
        "import sys, time\n"
        "from signaldart.state_store import ReplayStateStore\n"
        "with ReplayStateStore(Path(sys.argv[1])).run_lock('case-a'):\n"
        "    Path(sys.argv[2]).write_text('locked', encoding='utf-8')\n"
        "    time.sleep(10.5)\n"
    )
    child_environment = os.environ.copy()
    child_environment["PYTHONPATH"] = os.pathsep.join(
        filter(
            None,
            (
                str(Path(__file__).parents[1] / "src"),
                child_environment.get("PYTHONPATH"),
            ),
        )
    )
    child = subprocess.Popen(
        [
            sys.executable,
            "-c",
            child_script,
            str(state_root),
            str(acquired_marker),
        ],
        cwd=Path(__file__).parents[1],
        env=child_environment,
    )
    try:
        deadline = time.monotonic() + 10
        while not acquired_marker.exists() and time.monotonic() < deadline:
            if child.poll() is not None:
                pytest.fail(f"lock holder exited early with {child.returncode}")
            time.sleep(0.05)
        assert acquired_marker.exists()

        started = time.monotonic()
        with ReplayStateStore(state_root).run_lock("case-a"):
            elapsed = time.monotonic() - started

        assert elapsed >= 9.5
    finally:
        if child.poll() is None:
            child.terminate()
        child.wait(timeout=10)


def test_expected_state_cas_rejects_stage_regression_with_equal_payload(
    tmp_path: Path,
) -> None:
    store = ReplayStateStore(tmp_path / "state" / "replay")
    registry = _registry()
    initial = store.commit(
        "case-a",
        _state("case-a", stage="T1", run_id="run-t1"),
        registry,
    )
    advanced = store.commit(
        "case-a",
        _state("case-a", stage="T2", run_id="run-t2"),
        registry,
        expected_state=initial,
    )

    with pytest.raises(StateCommitError, match="stale|expected"):
        store.commit(
            "case-a",
            _state("case-a", stage="T1", run_id="stale-t1"),
            registry,
            expected_state=initial,
        )

    state, loaded_registry = store.load("case-a")
    assert state == advanced
    assert loaded_registry == registry
