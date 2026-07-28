from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

import pytest
import yaml

import signaldart.runner as runner_module
from signaldart.output_contracts import OutputValidationError
from signaldart.replay_loader import load_replay_case
from signaldart.runner import (
    RunnerExecutionError,
    RunnerValidationError,
    StageOrderError,
    StateDriftError,
    run_replay,
)
from signaldart.schemas import (
    DocumentExtraction,
    ManifestFile,
    ReplayBundle,
    ReplayRuntimeArtifact,
    WarningCode,
)
from signaldart.state_store import StateCommitError
from tests.test_replay_integration import make_harness, request


def test_t1_t2_and_same_t2_rerun_are_idempotent_with_unique_outputs(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)

    first = run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )
    second = run_replay(request(harness, "T2"), harness.dependencies)
    second_state, second_registry = harness.state_store.load(
        "replay_loader_case"
    )
    third = run_replay(request(harness, "T2"), harness.dependencies)

    assert first.new_submissions_found == 1
    assert second.new_submissions_found == 1
    assert third.new_submissions_found == 0
    assert third.events_processed == 0
    assert len({first.run_id, second.run_id, third.run_id}) == 3
    assert len({first.output_path, second.output_path, third.output_path}) == 3
    state, registry = harness.state_store.load("replay_loader_case")
    assert state.event_registry_sha256 == second_state.event_registry_sha256
    assert registry == second_registry
    assert state.processed_submission_ids == [
        "20260701000001",
        "20260710000002",
    ]
    assert len(registry.events) == 1
    assert registry.events[0].submission_ids == (
        "20260701000001",
        "20260710000002",
    )


def test_t2_then_t1_is_rejected_without_reset_and_state_is_unchanged(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)
    run_replay(request(harness, "T2", reset_state=True), harness.dependencies)
    before = harness.state_store.load("replay_loader_case")

    with pytest.raises(StageOrderError, match="non-monotonic"):
        run_replay(request(harness, "T1"), harness.dependencies)

    assert harness.state_store.load("replay_loader_case") == before


def test_invalid_stage_is_validated_before_destructive_reset(tmp_path: Path) -> None:
    harness = make_harness(tmp_path)
    run_replay(request(harness, "T1", reset_state=True), harness.dependencies)
    before = harness.state_store.load("replay_loader_case")

    with pytest.raises(Exception, match="stage|Stage"):
        run_replay(
            request(harness, "NOT-A-STAGE", reset_state=True),
            harness.dependencies,
        )

    assert harness.state_store.load("replay_loader_case") == before


def test_unsafe_case_is_rejected_before_destructive_reset(tmp_path: Path) -> None:
    harness = make_harness(tmp_path)
    run_replay(request(harness, "T1", reset_state=True), harness.dependencies)
    before = harness.state_store.load("replay_loader_case")
    unsafe = request(harness, "T1", reset_state=True).model_copy(
        update={"case_id": "../replay_loader_case"}
    )

    with pytest.raises(RunnerValidationError, match="case_id"):
        run_replay(unsafe, harness.dependencies)

    assert harness.state_store.load("replay_loader_case") == before


def test_config_and_manifest_drift_cannot_reuse_committed_case_state(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)
    run_replay(request(harness, "T1", reset_state=True), harness.dependencies)
    before = harness.state_store.load("replay_loader_case")

    config_payload = yaml.safe_load(harness.config_path.read_text("utf-8"))
    config_payload["outputs"]["root_dir"] = str(tmp_path / "other-outputs")
    harness.config_path.write_text(
        yaml.safe_dump(config_payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    with pytest.raises(StateDriftError, match="config"):
        run_replay(request(harness, "T2"), harness.dependencies)
    assert harness.state_store.load("replay_loader_case") == before

    harness.config_path.write_text(
        yaml.safe_dump(
            config_payload
            | {
                "outputs": {
                    **config_payload["outputs"],
                    "root_dir": str(harness.output_root),
                }
            },
            allow_unicode=True,
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    def drifted_loader(cases_root: Path, case_id: str, stage: str) -> ReplayBundle:
        bundle = load_replay_case(cases_root, case_id, stage)
        manifest = bundle.manifest.model_copy(update={"watchlist_path": "changed.csv"})
        return ReplayBundle.model_validate(
            bundle.model_copy(update={"manifest": manifest}).model_dump(mode="python")
        )

    drift_dependencies = harness.dependencies.model_copy(
        update={"replay_loader": drifted_loader}
    )
    with pytest.raises(RunnerValidationError, match="manifest|watchlist"):
        run_replay(request(harness, "T2"), drift_dependencies)
    assert harness.state_store.load("replay_loader_case") == before


def test_watchlist_byte_drift_rejects_t2_without_mutating_state(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)
    run_replay(request(harness, "T1", reset_state=True), harness.dependencies)
    before = harness.state_store.load("replay_loader_case")
    watchlist_path = tmp_path / "config" / "watchlist.csv"
    watchlist_path.write_text(
        watchlist_path.read_text("utf-8").replace(
            "Example Corp",
            "Example Corp Renamed",
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(StateDriftError, match="config"):
        run_replay(request(harness, "T2"), harness.dependencies)

    assert harness.state_store.load("replay_loader_case") == before


def test_watchlist_scope_rejects_non_member_before_reset(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)
    run_replay(request(harness, "T1", reset_state=True), harness.dependencies)
    before = harness.state_store.load("replay_loader_case")
    watchlist_path = tmp_path / "config" / "watchlist.csv"
    watchlist_path.write_text(
        watchlist_path.read_text("utf-8").replace(
            "00126380,Example Corp",
            "00000001,Other Corp",
            1,
        ),
        encoding="utf-8",
    )

    with pytest.raises(RunnerValidationError, match="outside.*watchlist"):
        run_replay(
            request(harness, "T2", reset_state=True),
            harness.dependencies,
        )

    assert harness.state_store.load("replay_loader_case") == before


def test_runner_parses_the_exact_config_snapshot_bound_to_state(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)
    snapshot = harness.config_path.read_bytes()
    dependencies = harness.dependencies.model_copy(
        update={"config_snapshot": snapshot}
    )
    changed = yaml.safe_load(snapshot.decode("utf-8"))
    changed["outputs"]["root_dir"] = str(tmp_path / "changed-output")
    harness.config_path.write_text(
        yaml.safe_dump(changed, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    result = run_replay(
        request(harness, "T1", reset_state=True),
        dependencies,
    )

    assert Path(result.output_path).parent == harness.output_root
    state, _ = harness.state_store.load("replay_loader_case")
    assert state.config_hash is not None


def test_output_failure_does_not_advance_state(tmp_path: Path) -> None:
    harness = make_harness(tmp_path)
    run_replay(request(harness, "T1", reset_state=True), harness.dependencies)
    before = harness.state_store.load("replay_loader_case")

    def broken_reporter(bundle: Any, output_root: Path) -> Any:
        raise OutputValidationError("injected output failure")

    dependencies = harness.dependencies.model_copy(
        update={"reporter": broken_reporter}
    )
    with pytest.raises(OutputValidationError, match="injected output failure"):
        run_replay(request(harness, "T2"), dependencies)

    assert harness.state_store.load("replay_loader_case") == before


def test_state_failure_leaves_old_state_and_promoted_output_for_unique_retry(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)
    run_replay(request(harness, "T1", reset_state=True), harness.dependencies)
    before = harness.state_store.load("replay_loader_case")

    class FailingCommitStore:
        def load(self, case_id: str) -> Any:
            return harness.state_store.load(case_id)

        def reset(self, case_id: str) -> None:
            harness.state_store.reset(case_id)

        def commit(self, case_id: str, state: Any, registry: Any) -> Any:
            raise StateCommitError("injected state failure")

    dependencies = harness.dependencies.model_copy(
        update={"state_store": FailingCommitStore()}
    )
    with pytest.raises(StateCommitError, match="injected state failure"):
        run_replay(request(harness, "T2"), dependencies)

    assert harness.state_store.load("replay_loader_case") == before
    outputs_after_failure = set(harness.output_root.iterdir())
    assert len(outputs_after_failure) == 2

    retried = run_replay(request(harness, "T2"), harness.dependencies)
    assert Path(retried.output_path).is_dir()
    assert Path(retried.output_path) not in outputs_after_failure


class FlakyDocumentExtractor:
    adapter_version = "upstage-document-parse-v1"
    network_capable = False

    def __init__(self) -> None:
        self.calls = 0

    def extract(self, request: Any) -> DocumentExtraction:
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("one event failed")
        return DocumentExtraction(submission_id=request.submission_id)


def _loader_with_correction_document(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = load_replay_case(cases_root, case_id, stage)
    relative_path = "documents/20260710000002.pdf"
    data = b"%PDF replay-only correction fixture"
    digest = hashlib.sha256(data).hexdigest()
    artifact = ReplayRuntimeArtifact(
        relative_path=relative_path,
        sha256=digest,
        data=data,
        role="document",
    )
    manifest = bundle.manifest.model_copy(
        update={
            "files": [
                *bundle.manifest.files,
                ManifestFile(path=relative_path, sha256=digest),
            ]
        }
    )
    return ReplayBundle.model_validate(
        bundle.model_copy(
            update={
                "manifest": manifest,
                "runtime_artifacts": (*bundle.runtime_artifacts, artifact),
            }
        ).model_dump(mode="python")
    )


def test_failed_submission_is_not_committed_and_is_retried(tmp_path: Path) -> None:
    extractor = FlakyDocumentExtractor()
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_correction_document,
        document_extractor=extractor,
        document_mode="fake",
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    failed = run_replay(request(harness, "T2"), harness.dependencies)
    failed_state, failed_registry = harness.state_store.load("replay_loader_case")

    assert failed.run_status == "partial_success"
    assert failed.new_submissions_found == 1
    assert failed.events_processed == 0
    assert failed_state.processed_submission_ids == ["20260701000001"]
    assert failed_registry.events[0].correction_count == 0

    retried = run_replay(request(harness, "T2"), harness.dependencies)
    retried_state, retried_registry = harness.state_store.load("replay_loader_case")
    assert retried.events_processed == 1
    assert retried_state.processed_submission_ids == [
        "20260701000001",
        "20260710000002",
    ]
    assert retried_registry.events[0].correction_count == 1


def test_final_analysis_failure_rolls_back_new_id_and_registry_then_retries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = make_harness(tmp_path)
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )
    real_analyse_event = runner_module._analyse_event
    calls = 0

    def fail_only_final_pass(**kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("final analysis failed")
        return real_analyse_event(**kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(
            runner_module,
            "_analyse_event",
            fail_only_final_pass,
        )
        failed = run_replay(request(harness, "T2"), harness.dependencies)

    failed_state, failed_registry = harness.state_store.load(
        "replay_loader_case"
    )
    assert failed.run_status == "partial_success"
    assert failed.events_processed == 0
    assert failed.companies_partial == 1
    assert failed_state.processed_submission_ids == ["20260701000001"]
    assert failed_registry.events[0].correction_count == 0

    retried = run_replay(request(harness, "T2"), harness.dependencies)
    retried_state, retried_registry = harness.state_store.load(
        "replay_loader_case"
    )
    assert retried.events_processed == 1
    assert retried_state.processed_submission_ids == [
        "20260701000001",
        "20260710000002",
    ]
    assert retried_registry.events[0].correction_count == 1


def test_all_event_failures_abort_without_advancing_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = make_harness(tmp_path)

    def fail_every_submission(**kwargs: Any) -> Any:
        raise RuntimeError("all event work failed")

    monkeypatch.setattr(
        runner_module,
        "_process_new_submission",
        fail_every_submission,
    )
    with pytest.raises(RunnerExecutionError, match="all Replay"):
        run_replay(
            request(harness, "T1", reset_state=True),
            harness.dependencies,
        )

    state, registry = harness.state_store.load("replay_loader_case")
    assert state.last_completed_stage is None
    assert state.processed_submission_ids == []
    assert registry.events == []


def _loader_with_unmatched_correction(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = load_replay_case(cases_root, case_id, stage)
    snapshots = tuple(
        snapshot.model_copy(update={"bond_round": "unmatched-round"})
        if snapshot.submission_id == "20260710000002"
        else snapshot
        for snapshot in bundle.cb_records
    )
    return ReplayBundle.model_validate(
        bundle.model_copy(update={"cb_records": snapshots}).model_dump(
            mode="python"
        )
    )


def test_unmatched_correction_is_warned_and_not_appended_twice(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_unmatched_correction,
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    second = run_replay(request(harness, "T2"), harness.dependencies)
    third = run_replay(request(harness, "T2"), harness.dependencies)
    state, registry = harness.state_store.load("replay_loader_case")

    assert second.run_status == "partial_success"
    assert WarningCode.UNMATCHED_CORRECTION in second.warnings
    assert second.companies_partial == 1
    assert second.events_processed == 0
    assert third.new_submissions_found == 0
    assert state.processed_submission_ids == [
        "20260701000001",
        "20260710000002",
    ]
    assert registry.events[0].correction_count == 0


def test_runtime_errors_abort_without_state_when_continue_is_disabled(
    tmp_path: Path,
) -> None:
    extractor = FlakyDocumentExtractor()
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_correction_document,
        document_extractor=extractor,
        document_mode="fake",
    )
    payload = yaml.safe_load(harness.config_path.read_text("utf-8"))
    payload["execution"]["continue_on_company_error"] = False
    harness.config_path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )
    before = harness.state_store.load("replay_loader_case")

    with pytest.raises(RunnerExecutionError, match="one event failed"):
        run_replay(request(harness, "T2"), harness.dependencies)

    assert harness.state_store.load("replay_loader_case") == before
