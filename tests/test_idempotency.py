from __future__ import annotations

import hashlib
import shutil
import threading
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

import signaldart.runner as runner_module
from signaldart.config import ConfigError
from signaldart.disclosure_pipeline import build_cb_snapshot
from signaldart.output_contracts import (
    OutputValidationError,
    validate_reporting_bundle,
)
from signaldart.replay_loader import load_replay_case
from signaldart.runner import (
    RunnerExecutionError,
    RunnerValidationError,
    StageOrderError,
    StateDriftError,
    run_replay,
)
from signaldart.schemas import (
    AnalysisScope,
    CollateralTerms,
    CorrectionKind,
    DocumentChangedField,
    DocumentExtraction,
    DocumentExtractionResult,
    DocumentOriginalReference,
    DocumentSnapshotField,
    ManifestFile,
    ReplayBundle,
    ReplayCorrectionLink,
    ReplayRuntimeArtifact,
    ReplayStage,
    WarningCode,
)
from signaldart.state_store import ReplayStateStore, StateCommitError
from tests.factories import event_factory
from tests.test_output_contracts import evidence_record
from tests.test_replay_integration import (
    CASE_SOURCE,
    _loader_with_document_and_seed,
    make_harness,
    request,
)


_CHAIN_IDS = (
    "20260526000523",
    "20260602000430",
    "20260619000567",
    "20260623000426",
    "20260629000396",
)


def _document_backed_chain_loader(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    base = load_replay_case(cases_root, case_id, "T2")
    original_template = base.disclosures[0]
    correction_template = base.disclosures[-1]
    disclosures = []
    snapshots = []
    for index, submission_id in enumerate(_CHAIN_IDS):
        receipt_date = date.fromisoformat(
            f"{submission_id[:4]}-{submission_id[4:6]}-{submission_id[6:8]}"
        )
        disclosure = (
            original_template
            if index == 0
            else correction_template
        ).model_copy(
            update={
                "submission_id": submission_id,
                "receipt_date": receipt_date,
                "raw_report_name": (
                    "주요사항보고서(전환사채권발행결정)"
                    if index == 0
                    else "[기재정정]주요사항보고서"
                    "(전환사채권발행결정)"
                ),
                "is_correction": index != 0,
                "correction_kind": (
                    CorrectionKind.NONE
                    if index == 0
                    else CorrectionKind.CONTENT
                ),
            }
        )
        disclosures.append(disclosure)
        row: dict[str, object] = {
            "rcept_no": submission_id,
            "corp_code": disclosure.corp_code,
        }
        sparse = index < len(_CHAIN_IDS) - 1
        if not sparse:
            row.update(
                {
                    "bd_tm": "20",
                    "bd_knd": "무기명식 무보증 사모 전환사채",
                    "bddd": "20260526",
                    "bd_fta": "10000000000",
                }
            )
        snapshots.append(
            build_cb_snapshot(
                row,
                disclosure,
                document_backed_sparse=sparse,
            )
        )

    stages = (
        ReplayStage(
            name="T1",
            as_of_datetime=datetime.fromisoformat(
                "2026-05-26T23:59:59+09:00"
            ),
            visible_submission_ids=(_CHAIN_IDS[0],),
        ),
        ReplayStage(
            name="T2",
            as_of_datetime=datetime.fromisoformat(
                "2026-06-29T23:59:59+09:00"
            ),
            visible_submission_ids=_CHAIN_IDS,
        ),
    )
    selected_stage = next(item for item in stages if item.name == stage)
    visible = set(selected_stage.visible_submission_ids)
    document_artifacts = tuple(
        ReplayRuntimeArtifact(
            relative_path=f"documents/{submission_id}.zip",
            sha256=hashlib.sha256(
                b"document-" + submission_id.encode()
            ).hexdigest(),
            data=b"document-" + submission_id.encode(),
            role="document",
        )
        for submission_id in _CHAIN_IDS
    )
    manifest = base.manifest.model_copy(
        update={
            "document_backed_submission_ids": _CHAIN_IDS[:-1],
            "correction_links": (
                ReplayCorrectionLink(
                    original_submission_id=_CHAIN_IDS[0],
                    correction_submission_ids=_CHAIN_IDS[1:],
                ),
            ),
            "stages": stages,
            "files": (
                *base.manifest.files,
                *(
                    ManifestFile(
                        path=artifact.relative_path,
                        sha256=artifact.sha256,
                    )
                    for artifact in document_artifacts
                ),
            ),
        }
    )
    return ReplayBundle.model_validate(
        base.model_copy(
            update={
                "manifest": manifest,
                "stage": selected_stage,
                "disclosures": tuple(
                    item
                    for item in disclosures
                    if item.submission_id in visible
                ),
                "cb_records": tuple(
                    item
                    for item in snapshots
                    if item.submission_id in visible
                ),
                "financial_candidates": tuple(
                    item
                    for item in base.financial_candidates
                    if item.receipt_date <= selected_stage.as_of_datetime.date()
                ),
                "history_events": (),
                "runtime_artifacts": (
                    *base.runtime_artifacts,
                    *document_artifacts,
                ),
            }
        ).model_dump(mode="python")
    )


class _ChainDocumentExtractor:
    adapter_version = "upstage-document-parse-v2"
    network_capable = False

    def __init__(
        self,
        *,
        unavailable: bool = False,
        fail_submission_id: str | None = None,
        reference_date: date | None = None,
    ) -> None:
        self.calls: list[str] = []
        self.unavailable = unavailable
        self.fail_submission_id = fail_submission_id
        self.reference_date = reference_date

    def extract(self, request):
        self.calls.append(request.submission_id)
        if self.unavailable or (
            request.submission_id == self.fail_submission_id
        ):
            return {"submission_id": "wrong"}
        reference = None
        if request.submission_id != _CHAIN_IDS[0]:
            reference = DocumentOriginalReference(
                first_submission_date=(
                    self.reference_date or date(2026, 5, 26)
                ),
                evidence_text="최초제출일 2026-05-26",
                source_page=None,
                source_section="정정신고 2번",
            )
        return DocumentExtraction(
            submission_id=request.submission_id,
            snapshot_fields=(
                DocumentSnapshotField(
                    field="bond_round",
                    value="20",
                    evidence_text="회차 20",
                    source_page=None,
                    source_section="본문",
                ),
                DocumentSnapshotField(
                    field="board_decision_date",
                    value=date(2026, 5, 26),
                    evidence_text="이사회결의일 2026-05-26",
                    source_page=None,
                    source_section="본문",
                ),
            ),
            original_reference=reference,
        )


def test_document_backed_chain_enriches_before_matching_and_is_idempotent(
    tmp_path: Path,
) -> None:
    extractor = _ChainDocumentExtractor()
    harness = make_harness(
        tmp_path,
        replay_loader=_document_backed_chain_loader,
        document_extractor=extractor,
        document_mode="fake",
    )

    t1 = run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )
    t2 = run_replay(
        request(harness, "T2"),
        harness.dependencies,
    )
    rerun = run_replay(
        request(harness, "T2"),
        harness.dependencies,
    )

    assert t1.new_submissions_found == 1
    assert t2.new_submissions_found == 4
    assert rerun.new_submissions_found == 0
    state, registry = harness.state_store.load("replay_loader_case")
    assert state.processed_submission_ids == list(_CHAIN_IDS)
    assert len(registry.events) == 1
    assert registry.events[0].event_id == "CB-00126380-20260526-20"
    assert registry.events[0].correction_count == 4
    assert extractor.calls == list(_CHAIN_IDS)


def test_document_backed_chain_accepts_one_day_publication_lag(
    tmp_path: Path,
) -> None:
    extractor = _ChainDocumentExtractor(
        reference_date=date(2026, 5, 25)
    )
    harness = make_harness(
        tmp_path,
        replay_loader=_document_backed_chain_loader,
        document_extractor=extractor,
        document_mode="fake",
    )

    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )
    t2 = run_replay(
        request(harness, "T2"),
        harness.dependencies,
    )

    assert t2.failures == []
    _, registry = harness.state_store.load("replay_loader_case")
    assert registry.events[0].correction_count == 4


def test_document_backed_original_unavailable_is_partial_without_event(
    tmp_path: Path,
) -> None:
    extractor = _ChainDocumentExtractor(unavailable=True)
    harness = make_harness(
        tmp_path,
        replay_loader=_document_backed_chain_loader,
        document_extractor=extractor,
        document_mode="fake",
    )

    run_log = run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    assert run_log.run_status.value == "partial_success"
    assert run_log.failures[0].pipeline_step == "submission_processing"
    assert WarningCode.DOCUMENT_EXTRACTION_UNAVAILABLE in run_log.warnings
    assert sorted(
        path.name for path in Path(run_log.output_path).iterdir()
    ) == [
        "analysis_findings.md",
        "daily_review.md",
        "evidence.csv",
        "portfolio_summary.csv",
        "run_log.json",
        "signals.csv",
    ]
    state, registry = harness.state_store.load("replay_loader_case")
    assert state.processed_submission_ids == []
    assert registry.events == []


def test_document_backed_chain_defers_later_links_after_first_failure(
    tmp_path: Path,
) -> None:
    extractor = _ChainDocumentExtractor(
        fail_submission_id=_CHAIN_IDS[1]
    )
    harness = make_harness(
        tmp_path,
        replay_loader=_document_backed_chain_loader,
        document_extractor=extractor,
        document_mode="fake",
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    t2 = run_replay(
        request(harness, "T2"),
        harness.dependencies,
    )

    failures = {
        failure.submission_id: failure.pipeline_step
        for failure in t2.failures
    }
    assert failures[_CHAIN_IDS[1]] == "submission_processing"
    assert all(
        failures[submission_id] == "dependency_resolution"
        for submission_id in _CHAIN_IDS[2:]
    )
    state, registry = harness.state_store.load("replay_loader_case")
    assert state.processed_submission_ids == [_CHAIN_IDS[0]]
    assert registry.events[0].correction_count == 0
    assert extractor.calls == [_CHAIN_IDS[0], _CHAIN_IDS[1]]


def _loader_with_two_distinct_events(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = load_replay_case(cases_root, case_id, stage)
    if stage != "T2":
        return bundle
    latest_disclosure = bundle.disclosures[-1].model_copy(
        update={
            "raw_report_name": "전환사채권발행결정",
            "is_correction": False,
            "correction_kind": CorrectionKind.NONE,
        }
    )
    latest_snapshot = bundle.cb_records[-1].model_copy(
        update={"bond_round": "2"},
    )
    return ReplayBundle.model_validate(
        bundle.model_copy(
            update={
                "disclosures": (
                    bundle.disclosures[0],
                    latest_disclosure,
                ),
                "cb_records": (
                    bundle.cb_records[0],
                    latest_snapshot,
                ),
            }
        ).model_dump(mode="python")
    )


def _loader_with_two_company_events(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = _loader_with_two_distinct_events(
        cases_root,
        case_id,
        stage,
    )
    if stage != "T2":
        return bundle
    latest_disclosure = bundle.disclosures[-1].model_copy(
        update={
            "corp_code": "00000002",
            "corp_name": "Example Two",
        }
    )
    latest_snapshot = bundle.cb_records[-1].model_copy(
        update={"corp_code": "00000002"},
    )
    return ReplayBundle.model_validate(
        bundle.model_copy(
            update={
                "disclosures": (
                    bundle.disclosures[0],
                    latest_disclosure,
                ),
                "cb_records": (
                    bundle.cb_records[0],
                    latest_snapshot,
                ),
            }
        ).model_dump(mode="python")
    )


def _loader_with_two_corrections(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    extra_submission_id = "20260710000003"
    bundle = load_replay_case(cases_root, case_id, stage)
    manifest_t2 = next(
        item for item in bundle.manifest.stages if item.name == "T2"
    )
    expanded_t2 = manifest_t2.model_copy(
        update={
            "visible_submission_ids": (
                *manifest_t2.visible_submission_ids,
                extra_submission_id,
            )
        }
    )
    expanded_manifest = bundle.manifest.model_copy(
        update={
            "stages": tuple(
                expanded_t2 if item.name == "T2" else item
                for item in bundle.manifest.stages
            )
        }
    )
    if stage != "T2":
        return ReplayBundle.model_validate(
            bundle.model_copy(
                update={"manifest": expanded_manifest}
            ).model_dump(mode="python")
        )
    correction = bundle.disclosures[-1]
    snapshot = bundle.cb_records[-1]
    later_correction = correction.model_copy(
        update={"submission_id": extra_submission_id}
    )
    later_snapshot = snapshot.model_copy(
        update={
            "submission_id": extra_submission_id,
            "sources": {
                field: source.model_copy(
                    update={
                        "source_submission_id": extra_submission_id
                    }
                )
                for field, source in snapshot.sources.items()
            },
        }
    )
    return ReplayBundle.model_validate(
        bundle.model_copy(
            update={
                "manifest": expanded_manifest,
                "stage": expanded_t2,
                "disclosures": (
                    *bundle.disclosures,
                    later_correction,
                ),
                "cb_records": (
                    *bundle.cb_records,
                    later_snapshot,
                ),
            }
        ).model_dump(mode="python")
    )


def _loader_with_recent_distinct_history(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = load_replay_case(cases_root, case_id, stage)
    history = event_factory(
        correction_count=0,
        event_id="history-20260708",
        receipt_date=date(2026, 7, 8),
        submission_prefix="202607080000",
    )
    return ReplayBundle.model_validate(
        bundle.model_copy(
            update={"history_events": (history,)}
        ).model_dump(mode="python")
    )


def _loader_with_older_history_inside_400_days(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = load_replay_case(cases_root, case_id, stage)
    history = event_factory(
        correction_count=0,
        event_id="history-20250625",
        receipt_date=date(2025, 6, 25),
        submission_prefix="202506250000",
    )
    return ReplayBundle.model_validate(
        bundle.model_copy(
            update={"history_events": (history,)}
        ).model_dump(mode="python")
    )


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


def test_same_case_concurrent_runs_serialize_before_loading_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = make_harness(tmp_path)
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )
    original_load = harness.state_store.load
    load_barrier = threading.Barrier(2)
    load_calls = 0
    load_calls_lock = threading.Lock()

    def coordinated_load(case_id: str) -> Any:
        nonlocal load_calls
        loaded = original_load(case_id)
        with load_calls_lock:
            load_calls += 1
            call_number = load_calls
        if call_number <= 2:
            try:
                load_barrier.wait(timeout=1)
            except threading.BrokenBarrierError:
                pass
        return loaded

    monkeypatch.setattr(harness.state_store, "load", coordinated_load)
    results: list[Any] = []
    errors: list[BaseException] = []

    def invoke() -> None:
        try:
            results.append(
                run_replay(request(harness, "T2"), harness.dependencies)
            )
        except BaseException as exc:
            errors.append(exc)

    workers = [threading.Thread(target=invoke) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=15)

    assert all(not worker.is_alive() for worker in workers)
    assert errors == []
    assert sorted(result.new_submissions_found for result in results) == [0, 1]
    assert sorted(result.events_processed for result in results) == [0, 1]


def test_cumulative_replay_keeps_old_state_and_reports_365d_events(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_two_distinct_events,
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )
    second = run_replay(request(harness, "T2"), harness.dependencies)
    _, registry = harness.state_store.load("replay_loader_case")
    portfolio = harness.reporter.bundles[-1].portfolio_analyses[0]

    assert second.new_submissions_found == 1
    assert len(registry.events) == 2
    assert portfolio.query_start_date == date(2025, 7, 11)
    assert portfolio.event_count == 2


def test_selected_correction_counts_its_original_version(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)

    run_replay(
        request(harness, "T2", reset_state=True),
        harness.dependencies,
    )
    portfolio = harness.reporter.bundles[-1].portfolio_analyses[0]

    assert portfolio.submission_count == 2
    assert portfolio.correction_submission_count == 1
    assert portfolio.event_count == 1


def test_f1_fixed_365d_window_counts_corrected_current_original(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_recent_distinct_history,
    )
    run_replay(
        request(harness, "T2", reset_state=True),
        harness.dependencies,
    )

    signal = next(
        item
        for item in harness.reporter.bundles[-1].results[0].signals
        if item.code == "F1"
    )
    assert signal.value == 2
    assert signal.evaluation_status == "triggered"


def test_f1_fixed_365d_window_excludes_older_history(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_older_history_inside_400_days,
    )
    result = run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    signal = next(
        item
        for item in harness.reporter.bundles[-1].results[0].signals
        if item.code == "F1"
    )
    assert result.events_processed == 1
    assert signal.value == 1
    assert signal.evaluation_status == "not_triggered"


def test_pilot_company_count_comes_from_pilot_case_not_watchlist(
    tmp_path: Path,
) -> None:
    def pilot_loader(
        cases_root: Path,
        case_id: str,
        stage: str,
    ) -> ReplayBundle:
        bundle = load_replay_case(cases_root, case_id, stage)
        manifest = bundle.manifest.model_copy(
            update={"scope": AnalysisScope.PILOT}
        )
        return ReplayBundle.model_validate(
            bundle.model_copy(
                update={
                    "scope": AnalysisScope.PILOT,
                    "manifest": manifest,
                }
            ).model_dump(mode="python")
        )

    harness = make_harness(tmp_path, replay_loader=pilot_loader)

    run_log = run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    analysis = harness.reporter.bundles[-1].portfolio_analyses[0]
    assert analysis.scope is AnalysisScope.PILOT
    assert analysis.company_count == 1
    assert (
        run_log.companies_succeeded
        + run_log.companies_partial
        + run_log.companies_failed
        == 1
    )


def test_watchlist_company_counts_cover_the_full_active_watchlist(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)

    run_log = run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    assert run_log.watchlist_count == 8
    assert run_log.companies_succeeded == 7
    assert run_log.companies_partial == 1
    assert run_log.companies_failed == 0


def test_events_processed_counts_events_not_same_event_submissions(
    tmp_path: Path,
) -> None:
    extra_submission_id = "20260710000003"

    def two_correction_loader(
        cases_root: Path,
        case_id: str,
        stage: str,
    ) -> ReplayBundle:
        bundle = load_replay_case(cases_root, case_id, stage)
        manifest_t2 = next(
            item for item in bundle.manifest.stages if item.name == "T2"
        )
        expanded_t2 = manifest_t2.model_copy(
            update={
                "visible_submission_ids": (
                    *manifest_t2.visible_submission_ids,
                    extra_submission_id,
                )
            }
        )
        expanded_manifest = bundle.manifest.model_copy(
            update={
                "stages": tuple(
                    expanded_t2 if item.name == "T2" else item
                    for item in bundle.manifest.stages
                )
            }
        )
        if stage != "T2":
            return ReplayBundle.model_validate(
                bundle.model_copy(
                    update={"manifest": expanded_manifest}
                ).model_dump(mode="python")
            )
        second_disclosure = bundle.disclosures[-1]
        second_snapshot = bundle.cb_records[-1]
        extra_disclosure = second_disclosure.model_copy(
            update={"submission_id": extra_submission_id}
        )
        extra_snapshot = second_snapshot.model_copy(
            update={
                "submission_id": extra_submission_id,
                "receipt_date": date(2026, 7, 10),
                "payment_date": date(2026, 10, 1),
                "raw_values": {
                    **second_snapshot.raw_values,
                    "payment_date": "20261001",
                },
                "sources": {
                    field: source.model_copy(
                        update={"source_submission_id": extra_submission_id}
                    )
                    for field, source in second_snapshot.sources.items()
                },
            }
        )
        return ReplayBundle.model_validate(
            bundle.model_copy(
                update={
                    "manifest": expanded_manifest,
                    "stage": expanded_t2,
                    "disclosures": (
                        *bundle.disclosures,
                        extra_disclosure,
                    ),
                    "cb_records": (*bundle.cb_records, extra_snapshot),
                }
            ).model_dump(mode="python")
        )

    harness = make_harness(tmp_path, replay_loader=two_correction_loader)
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    result = run_replay(
        request(harness, "T2"),
        harness.dependencies,
    )
    _, registry = harness.state_store.load("replay_loader_case")

    assert result.new_submissions_found == 2
    assert result.events_processed == 1
    assert len(registry.events) == 1
    assert registry.events[0].correction_count == 2


def test_shared_identical_analysis_evidence_is_emitted_once() -> None:
    shared = evidence_record(
        "EV-SHARED-F1",
        claim_code="F1_COUNT",
        result=2,
        parent_evidence_ids=["EV-PARENT"],
    )
    analyses = [
        SimpleNamespace(evidence=(shared,)),
        SimpleNamespace(
            evidence=(
                shared.model_copy(),
            )
        ),
    ]

    merged = runner_module._merge_analysis_evidence(analyses)

    assert merged == [shared]


def test_shared_evidence_id_with_different_payload_is_rejected() -> None:
    shared = evidence_record(
        "EV-SHARED-F1",
        claim_code="F1_COUNT",
        result=2,
        parent_evidence_ids=["EV-PARENT"],
    )
    collision = shared.model_copy(update={"result": 3})
    analyses = [
        SimpleNamespace(evidence=(shared,)),
        SimpleNamespace(evidence=(collision,)),
    ]

    with pytest.raises(RunnerExecutionError, match="evidence.*collision"):
        runner_module._merge_analysis_evidence(analyses)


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


@pytest.mark.parametrize("lookback_days", [0, 5, 400, 10**12])
def test_non_365_lookback_is_rejected_before_destructive_reset(
    tmp_path: Path,
    lookback_days: int,
) -> None:
    harness = make_harness(tmp_path)
    run_replay(request(harness, "T1", reset_state=True), harness.dependencies)
    before = harness.state_store.load("replay_loader_case")
    payload = yaml.safe_load(harness.config_path.read_text("utf-8"))
    payload["monitoring"]["recent_event_lookback_days"] = lookback_days
    harness.config_path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    with pytest.raises(
        ConfigError,
        match="recent_event_lookback_days",
    ):
        run_replay(
            request(harness, "T1", reset_state=True),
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


@pytest.mark.parametrize("writable_kind", ["state", "output", "cache"])
def test_writable_roots_cannot_overlap_fixtures_before_destructive_reset(
    tmp_path: Path,
    writable_kind: str,
) -> None:
    harness = make_harness(tmp_path)
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )
    before = harness.state_store.load("replay_loader_case")
    payload = yaml.safe_load(harness.config_path.read_text("utf-8"))
    overlapping_root = {
        "state": harness.state_store.root,
        "output": harness.output_root,
        "cache": harness.state_store.root.parent / "cache",
    }[writable_kind]
    payload["replay"]["cases_root"] = str(overlapping_root)
    harness.config_path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    def retained_fixture_loader(
        cases_root: Path,
        case_id: str,
        stage: str,
    ) -> ReplayBundle:
        del cases_root
        return load_replay_case(CASE_SOURCE.parent, case_id, stage)

    dependencies = harness.dependencies.model_copy(
        update={"replay_loader": retained_fixture_loader}
    )
    with pytest.raises(
        RunnerValidationError,
        match="writable.*separate.*Replay fixtures",
    ):
        run_replay(
            request(harness, "T1", reset_state=True),
            dependencies,
        )

    assert harness.state_store.load("replay_loader_case") == before


def test_injected_state_store_fixture_overlap_is_rejected_before_run_lock(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)
    fixture_root = tmp_path / "immutable-fixtures"
    fixture_root.mkdir()
    payload = yaml.safe_load(harness.config_path.read_text("utf-8"))
    payload["replay"]["cases_root"] = str(fixture_root)
    harness.config_path.write_text(
        yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    def retained_fixture_loader(
        cases_root: Path,
        case_id: str,
        stage: str,
    ) -> ReplayBundle:
        del cases_root
        return load_replay_case(CASE_SOURCE.parent, case_id, stage)

    dependencies = harness.dependencies.model_copy(
        update={
            "replay_loader": retained_fixture_loader,
            "state_store": ReplayStateStore(fixture_root),
        }
    )
    with pytest.raises(
        RunnerValidationError,
        match="injected state store.*separate.*Replay fixtures",
    ):
        run_replay(
            request(harness, "T1", reset_state=True),
            dependencies,
        )

    assert list(fixture_root.iterdir()) == []


@pytest.mark.parametrize("invalid_root", ["output", "cache"])
def test_invalid_writable_root_type_is_rejected_before_reset(
    tmp_path: Path,
    invalid_root: str,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_document_and_seed,
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )
    before = harness.state_store.load("replay_loader_case")
    payload = yaml.safe_load(harness.config_path.read_text("utf-8"))
    if invalid_root == "output":
        invalid_path = tmp_path / "output-is-a-file"
        invalid_path.write_text("not a directory", encoding="utf-8")
        payload["outputs"]["root_dir"] = str(invalid_path)
        harness.config_path.write_text(
            yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
    else:
        invalid_path = harness.state_store.root.parent / "cache"
        if invalid_path.exists():
            shutil.rmtree(invalid_path)
        invalid_path.write_text("not a directory", encoding="utf-8")

    with pytest.raises(
        RunnerValidationError,
        match=(
            "writable output root.*directory"
            if invalid_root == "output"
            else "writable runtime cache root.*directory"
        ),
    ):
        run_replay(
            request(harness, "T1", reset_state=True),
            harness.dependencies,
        )

    assert harness.state_store.load("replay_loader_case") == before


def test_invalid_cache_seed_parent_is_rejected_before_reset(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_document_and_seed,
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )
    before = harness.state_store.load("replay_loader_case")
    invalid_parent = (
        harness.state_store.root.parent / "cache" / "replay"
    )
    shutil.rmtree(invalid_parent)
    invalid_parent.write_text("not a directory", encoding="utf-8")

    with pytest.raises(
        RunnerValidationError,
        match="writable runtime cache.*directory",
    ):
        run_replay(
            request(harness, "T1", reset_state=True),
            harness.dependencies,
        )

    assert harness.state_store.load("replay_loader_case") == before


def test_invalid_common_cache_parent_is_rejected_without_seed_artifacts(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )
    before = harness.state_store.load("replay_loader_case")
    invalid_parent = (
        harness.state_store.root.parent / "cache" / "replay"
    )
    invalid_parent.parent.mkdir(parents=True, exist_ok=True)
    invalid_parent.write_text("not a directory", encoding="utf-8")

    with pytest.raises(
        RunnerValidationError,
        match="writable runtime cache.*directory",
    ):
        run_replay(
            request(harness, "T1", reset_state=True),
            harness.dependencies,
        )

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

        def commit(
            self,
            case_id: str,
            state: Any,
            registry: Any,
            *,
            expected_state: Any,
        ) -> Any:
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


def _loader_with_document_only_payment_dates(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = _loader_with_correction_document(cases_root, case_id, stage)
    snapshots = []
    for snapshot in bundle.cb_records:
        presence = dict(snapshot.field_presence)
        presence["payment_date"] = False
        sources = dict(snapshot.sources)
        sources.pop("payment_date", None)
        raw_values = dict(snapshot.raw_values)
        raw_values.pop("payment_date", None)
        snapshots.append(
            snapshot.model_copy(
                update={
                    "payment_date": None,
                    "field_presence": presence,
                    "sources": sources,
                    "raw_values": raw_values,
                }
            )
        )
    return ReplayBundle.model_validate(
        bundle.model_copy(update={"cb_records": snapshots}).model_dump(
            mode="python"
        )
    )


def _loader_with_document_only_counterparty_metadata(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = _loader_with_correction_document(cases_root, case_id, stage)
    snapshots = []
    for snapshot in bundle.cb_records:
        presence = dict(snapshot.field_presence)
        sources = dict(snapshot.sources)
        raw_values = dict(snapshot.raw_values)
        presence["counterparty_metadata"] = False
        sources.pop("counterparty_metadata", None)
        raw_values.pop("counterparty_metadata", None)
        snapshots.append(
            snapshot.model_copy(
                update={
                    "counterparty_metadata": {},
                    "field_presence": presence,
                    "sources": sources,
                    "raw_values": raw_values,
                }
            )
        )
    return ReplayBundle.model_validate(
        bundle.model_copy(update={"cb_records": snapshots}).model_dump(
            mode="python"
        )
    )


def _loader_with_prior_structured_payment_only(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = _loader_with_correction_document(cases_root, case_id, stage)
    snapshots = []
    for snapshot in bundle.cb_records:
        if snapshot.submission_id != "20260710000002":
            snapshots.append(snapshot)
            continue
        presence = dict(snapshot.field_presence)
        presence["payment_date"] = False
        sources = dict(snapshot.sources)
        sources.pop("payment_date", None)
        raw_values = dict(snapshot.raw_values)
        raw_values.pop("payment_date", None)
        snapshots.append(
            snapshot.model_copy(
                update={
                    "payment_date": None,
                    "field_presence": presence,
                    "sources": sources,
                    "raw_values": raw_values,
                }
            )
        )
    return ReplayBundle.model_validate(
        bundle.model_copy(update={"cb_records": snapshots}).model_dump(
            mode="python"
        )
    )


def _loader_with_prior_explicit_null_payment(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = _loader_with_prior_structured_payment_only(
        cases_root,
        case_id,
        stage,
    )
    snapshots = []
    for snapshot in bundle.cb_records:
        if snapshot.submission_id != "20260701000001":
            snapshots.append(snapshot)
            continue
        raw_values = dict(snapshot.raw_values)
        raw_values["payment_date"] = None
        snapshots.append(
            snapshot.model_copy(
                update={
                    "payment_date": None,
                    "raw_values": raw_values,
                }
            )
        )
    return ReplayBundle.model_validate(
        bundle.model_copy(update={"cb_records": snapshots}).model_dump(
            mode="python"
        )
    )


def _loader_with_prior_collateral_details(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = _loader_with_correction_document(cases_root, case_id, stage)
    snapshots = []
    for snapshot in bundle.cb_records:
        if snapshot.submission_id != "20260701000001":
            snapshots.append(snapshot)
            continue
        presence = dict(snapshot.field_presence)
        sources = dict(snapshot.sources)
        raw_values = dict(snapshot.raw_values)
        template_source = snapshot.sources["amount_krw"]
        for field in (
            "collateral.exists",
            "collateral.amount_krw",
            "collateral.provider",
        ):
            presence[field] = True
            sources[field] = template_source.model_copy(
                update={"source_path": f"cvbdIsDecsn.{field}"}
            )
        raw_values["collateral.exists"] = True
        raw_values["collateral.amount_krw"] = 100
        raw_values["collateral.provider"] = "Example Provider"
        snapshots.append(
            snapshot.model_copy(
                update={
                    "collateral": CollateralTerms(
                        exists=True,
                        amount_krw=100,
                        provider="Example Provider",
                    ),
                    "field_presence": presence,
                    "sources": sources,
                    "raw_values": raw_values,
                }
            )
        )
    return ReplayBundle.model_validate(
        bundle.model_copy(update={"cb_records": snapshots}).model_dump(
            mode="python"
        )
    )


def _loader_with_ordered_collateral_fields(
    cases_root: Path,
    case_id: str,
    stage: str,
) -> ReplayBundle:
    bundle = _loader_with_correction_document(cases_root, case_id, stage)
    snapshots = []
    for snapshot in bundle.cb_records:
        is_original = snapshot.submission_id == "20260701000001"
        presence = dict(snapshot.field_presence)
        sources = dict(snapshot.sources)
        raw_values = dict(snapshot.raw_values)
        template_source = snapshot.sources["amount_krw"]
        presence["collateral.exists"] = True
        sources["collateral.exists"] = template_source.model_copy(
            update={"source_path": "cvbdIsDecsn.collateral.exists"}
        )
        raw_values["collateral.exists"] = True
        amount = None if is_original else 200
        if amount is not None:
            presence["collateral.amount_krw"] = True
            sources[
                "collateral.amount_krw"
            ] = template_source.model_copy(
                update={
                    "source_path": "cvbdIsDecsn.collateral.amount_krw"
                }
            )
            raw_values["collateral.amount_krw"] = amount
        snapshots.append(
            snapshot.model_copy(
                update={
                    "collateral": CollateralTerms(
                        exists=True,
                        amount_krw=amount,
                    ),
                    "field_presence": presence,
                    "sources": sources,
                    "raw_values": raw_values,
                }
            )
        )
    return ReplayBundle.model_validate(
        bundle.model_copy(update={"cb_records": snapshots}).model_dump(
            mode="python"
        )
    )


class BeforeAfterDocumentExtractor:
    adapter_version = "upstage-document-parse-v1"
    network_capable = False

    def __init__(self) -> None:
        self.calls = 0

    def extract(self, request: Any) -> DocumentExtraction:
        self.calls += 1
        return DocumentExtraction(
            submission_id=request.submission_id,
            changed_fields=[
                DocumentChangedField(
                    field="payment_date",
                    before="2026-09-01",
                    after="2026-10-01",
                    evidence_text="납입일 정정",
                    source_page=2,
                    source_section=None,
                )
            ],
        )


class PaymentAndUnsupportedCollateralExtractor:
    adapter_version = "upstage-document-parse-v1"
    network_capable = False

    def extract(self, request: Any) -> DocumentExtraction:
        return DocumentExtraction(
            submission_id=request.submission_id,
            changed_fields=[
                DocumentChangedField(
                    field="payment_date",
                    before="2026-09-01",
                    after="2026-10-01",
                    evidence_text="납입일 정정",
                    source_page=2,
                    source_section=None,
                ),
                DocumentChangedField(
                    field="collateral.amount_krw",
                    before=100,
                    after=200,
                    evidence_text="담보금액 정정",
                    source_page=3,
                    source_section=None,
                ),
            ],
        )


class CollateralBeforeAfterExtractor:
    adapter_version = "upstage-document-parse-v1"
    network_capable = False

    def extract(self, request: Any) -> DocumentExtraction:
        return DocumentExtraction(
            submission_id=request.submission_id,
            changed_fields=[
                DocumentChangedField(
                    field="collateral.exists",
                    before=False,
                    after=True,
                    evidence_text="담보 여부 정정",
                    source_page=4,
                    source_section=None,
                )
            ],
        )


class NullBeforeDocumentExtractor:
    adapter_version = "upstage-document-parse-v1"
    network_capable = False

    def extract(self, request: Any) -> DocumentExtraction:
        return DocumentExtraction(
            submission_id=request.submission_id,
            changed_fields=[
                DocumentChangedField(
                    field="payment_date",
                    before=None,
                    after="2026-10-01",
                    evidence_text="납입일 신규 기재",
                    source_page=2,
                    source_section=None,
                )
            ],
        )


class NullCollateralBeforeExtractor:
    adapter_version = "upstage-document-parse-v1"
    network_capable = False

    def __init__(self) -> None:
        self.calls = 0

    def extract(self, request: Any) -> DocumentExtraction:
        self.calls += 1
        return DocumentExtraction(
            submission_id=request.submission_id,
            changed_fields=[
                DocumentChangedField(
                    field="collateral.exists",
                    before=None,
                    after=True,
                    evidence_text="담보 여부 신규 기재",
                    source_page=4,
                    source_section=None,
                )
            ],
        )


class NullCounterpartyMetadataBeforeExtractor:
    adapter_version = "upstage-document-parse-v1"
    network_capable = False

    def __init__(self) -> None:
        self.calls = 0

    def extract(self, request: Any) -> DocumentExtraction:
        self.calls += 1
        return DocumentExtraction(
            submission_id=request.submission_id,
            changed_fields=[
                DocumentChangedField(
                    field="counterparty_metadata",
                    before=None,
                    after={"country": "KR"},
                    evidence_text="인수인 정보 신규 기재",
                    source_page=5,
                    source_section=None,
                )
            ],
        )


class OrderedCollateralExtractor:
    adapter_version = "upstage-document-parse-v1"
    network_capable = False

    def extract(self, request: Any) -> DocumentExtraction:
        return DocumentExtraction(
            submission_id=request.submission_id,
            changed_fields=[
                DocumentChangedField(
                    field="collateral.amount_krw",
                    before=100,
                    after=200,
                    evidence_text="담보금액 정정",
                    source_page=3,
                    source_section=None,
                ),
                DocumentChangedField(
                    field="collateral.exists",
                    before=False,
                    after=True,
                    evidence_text="담보 여부 정정",
                    source_page=4,
                    source_section=None,
                ),
            ],
        )


class DuplicatePaymentDocumentExtractor:
    adapter_version = "upstage-document-parse-v1"
    network_capable = False

    def extract(self, request: Any) -> DocumentExtraction:
        return DocumentExtraction(
            submission_id=request.submission_id,
            changed_fields=[
                DocumentChangedField(
                    field="payment_date",
                    before="2026-09-01",
                    after="2026-10-01",
                    evidence_text="첫 행",
                    source_page=2,
                    source_section=None,
                ),
                DocumentChangedField(
                    field="payment_date",
                    before="2026-09-15",
                    after="2026-10-15",
                    evidence_text="중복 행",
                    source_page=3,
                    source_section=None,
                ),
            ],
        )


def test_document_ai_enriches_both_versions_for_f5_evidence(
    tmp_path: Path,
) -> None:
    extractor = BeforeAfterDocumentExtractor()
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_document_only_payment_dates,
        document_extractor=extractor,
        document_mode="fake",
    )

    run_replay(
        request(harness, "T2", reset_state=True),
        harness.dependencies,
    )

    _, registry = harness.state_store.load("replay_loader_case")
    event = registry.events[0]
    assert extractor.calls == 1
    assert [
        snapshot.payment_date for snapshot in event.snapshot_history
    ] == [date(2026, 9, 1), date(2026, 10, 1)]
    assert all(
        snapshot.sources["payment_date"].source_type == "document_ai"
        and snapshot.sources["payment_date"].source_submission_id
        == "20260710000002"
        for snapshot in event.snapshot_history
    )

    reporting_bundle = harness.reporter.bundles[-1]
    f5 = next(
        signal
        for signal in reporting_bundle.results[0].signals
        if signal.code == "F5"
    )
    assert f5.evaluation_status == "triggered"
    assert f5.evidence_ids
    assert reporting_bundle.results[0].data_quality != "FAILED"
    assert (
        WarningCode.EVIDENCE_COVERAGE_MISSING
        not in reporting_bundle.results[0].warning_codes
    )
    payment_evidence = [
        record
        for record in reporting_bundle.evidence
        if record.field_or_account == "payment_date"
        and record.claim_code
        in {"F5_BEFORE:payment_date", "F5_AFTER:payment_date"}
    ]
    assert {record.normalized_value for record in payment_evidence} == {
        date(2026, 9, 1),
        date(2026, 10, 1),
    }
    assert all(
        record.source_type == "document_ai"
        and record.source_submission_id == "20260710000002"
        for record in payment_evidence
    )


def test_document_ai_before_enrichment_commits_after_normal_t1_then_t2(
    tmp_path: Path,
) -> None:
    extractor = BeforeAfterDocumentExtractor()
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_document_only_payment_dates,
        document_extractor=extractor,
        document_mode="fake",
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    result = run_replay(request(harness, "T2"), harness.dependencies)
    first_bundle = harness.reporter.bundles[-1]
    first_f5 = next(
        signal
        for signal in first_bundle.results[0].signals
        if signal.code == "F5"
    )
    first_payment_evidence = {
        record.evidence_id
        for record in first_bundle.evidence
        if record.field_or_account == "payment_date"
        and record.claim_code
        in {"F5_BEFORE:payment_date", "F5_AFTER:payment_date"}
    }
    rerun = run_replay(request(harness, "T2"), harness.dependencies)
    rerun_bundle = harness.reporter.bundles[-1]
    rerun_f5 = next(
        signal
        for signal in rerun_bundle.results[0].signals
        if signal.code == "F5"
    )

    _, registry = harness.state_store.load("replay_loader_case")
    assert result.events_processed == 1
    assert rerun.new_submissions_found == 0
    assert extractor.calls == 1
    assert [
        snapshot.payment_date
        for snapshot in registry.events[0].snapshot_history
    ] == [date(2026, 9, 1), date(2026, 10, 1)]
    assert rerun_f5.evaluation_status == first_f5.evaluation_status
    assert set(rerun_f5.evidence_ids) == set(first_f5.evidence_ids)
    assert {
        record.evidence_id
        for record in rerun_bundle.evidence
        if record.field_or_account == "payment_date"
        and record.claim_code
        in {"F5_BEFORE:payment_date", "F5_AFTER:payment_date"}
    } == first_payment_evidence


def test_document_ai_prior_conflict_commits_after_normal_t1_then_t2(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_prior_structured_payment_only,
        document_extractor=BeforeAfterDocumentExtractor(),
        document_mode="fake",
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    result = run_replay(request(harness, "T2"), harness.dependencies)

    _, registry = harness.state_store.load("replay_loader_case")
    prior, current = registry.events[0].snapshot_history
    assert result.events_processed == 1
    assert prior.payment_date is None
    assert [conflict.field_path for conflict in prior.conflicts] == [
        "payment_date"
    ]
    assert (
        prior.conflicts[0].document_candidate.source.source_submission_id
        == current.submission_id
    )


def test_document_ai_explicit_null_structured_value_can_be_quarantined(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_prior_explicit_null_payment,
        document_extractor=BeforeAfterDocumentExtractor(),
        document_mode="fake",
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    result = run_replay(request(harness, "T2"), harness.dependencies)

    _, registry = harness.state_store.load("replay_loader_case")
    prior, current = registry.events[0].snapshot_history
    assert result.events_processed == 1
    assert prior.payment_date is None
    assert prior.conflicts[0].structured_candidate.value is None
    assert prior.conflicts[0].document_candidate.value == "2026-09-01"
    assert current.payment_date == date(2026, 10, 1)


def test_document_ai_unsupported_nested_before_does_not_rewrite_prior_warning(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_document_only_payment_dates,
        document_extractor=PaymentAndUnsupportedCollateralExtractor(),
        document_mode="fake",
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    run_replay(request(harness, "T2"), harness.dependencies)

    _, registry = harness.state_store.load("replay_loader_case")
    prior, current = registry.events[0].snapshot_history
    assert prior.payment_date == date(2026, 9, 1)
    assert (
        WarningCode.DOCUMENT_EXTRACTION_UNAVAILABLE
        not in prior.warning_codes
    )
    assert (
        WarningCode.DOCUMENT_EXTRACTION_UNAVAILABLE
        in current.warning_codes
    )


def test_document_ai_explicit_null_before_commits_as_known_absence(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_document_only_payment_dates,
        document_extractor=NullBeforeDocumentExtractor(),
        document_mode="fake",
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    result = run_replay(request(harness, "T2"), harness.dependencies)

    _, registry = harness.state_store.load("replay_loader_case")
    prior, current = registry.events[0].snapshot_history
    assert result.events_processed == 1
    assert prior.field_presence["payment_date"] is True
    assert prior.payment_date is None
    assert prior.raw_values["payment_date"] is None
    assert prior.sources["payment_date"].source_type == "document_ai"
    assert current.payment_date == date(2026, 10, 1)


def test_document_ai_null_collateral_before_commits_and_reruns(
    tmp_path: Path,
) -> None:
    extractor = NullCollateralBeforeExtractor()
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

    result = run_replay(request(harness, "T2"), harness.dependencies)
    rerun = run_replay(request(harness, "T2"), harness.dependencies)

    _, registry = harness.state_store.load("replay_loader_case")
    prior, current = registry.events[0].snapshot_history
    assert result.events_processed == 1
    assert rerun.new_submissions_found == 0
    assert extractor.calls == 1
    assert prior.collateral is None
    assert prior.field_presence["collateral.exists"] is True
    assert prior.raw_values["collateral.exists"] is None
    assert (
        prior.sources["collateral.exists"].source_submission_id
        == current.submission_id
    )
    assert current.collateral is not None
    assert current.collateral.exists is True


def test_document_ai_null_counterparty_metadata_before_commits_and_reruns(
    tmp_path: Path,
) -> None:
    extractor = NullCounterpartyMetadataBeforeExtractor()
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_document_only_counterparty_metadata,
        document_extractor=extractor,
        document_mode="fake",
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    result = run_replay(request(harness, "T2"), harness.dependencies)
    correction_bundle = harness.reporter.bundles[-1]
    rerun = run_replay(request(harness, "T2"), harness.dependencies)

    _, registry = harness.state_store.load("replay_loader_case")
    prior, current = registry.events[0].snapshot_history
    assert result.events_processed == 1
    assert rerun.new_submissions_found == 0
    assert extractor.calls == 1
    assert prior.counterparty_metadata == {}
    assert prior.field_presence["counterparty_metadata"] is True
    assert prior.raw_values["counterparty_metadata"] is None
    assert (
        prior.sources["counterparty_metadata"].source_submission_id
        == current.submission_id
    )
    assert current.counterparty_metadata == {"country": "KR"}
    assert not any(
        record.claim_code == "F5_DIFF"
        and record.field_or_account is not None
        and record.field_or_account.startswith("counterparty_metadata")
        for record in correction_bundle.evidence
    )


def test_document_ai_collateral_order_clears_transient_prior_raw_values(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_ordered_collateral_fields,
        document_extractor=OrderedCollateralExtractor(),
        document_mode="fake",
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    result = run_replay(request(harness, "T2"), harness.dependencies)

    _, registry = harness.state_store.load("replay_loader_case")
    prior, current = registry.events[0].snapshot_history
    assert result.events_processed == 1
    assert prior.collateral is None
    assert [conflict.field_path for conflict in prior.conflicts] == [
        "collateral.exists"
    ]
    assert not any(
        path.startswith("collateral.") for path in prior.raw_values
    )
    assert current.collateral is not None
    assert current.collateral.amount_krw == 200


def test_document_ai_duplicate_changed_field_fails_closed(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_document_only_payment_dates,
        document_extractor=DuplicatePaymentDocumentExtractor(),
        document_mode="fake",
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    result = run_replay(request(harness, "T2"), harness.dependencies)

    _, registry = harness.state_store.load("replay_loader_case")
    assert result.events_processed == 1
    assert registry.events[0].correction_count == 1
    assert all(
        snapshot.payment_date is None
        for snapshot in registry.events[0].snapshot_history
    )
    assert (
        WarningCode.DOCUMENT_EXTRACTION_UNAVAILABLE
        in result.warnings
    )


def test_document_ai_collateral_root_conflict_clears_prior_details_on_t2(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_prior_collateral_details,
        document_extractor=CollateralBeforeAfterExtractor(),
        document_mode="fake",
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )

    run_replay(request(harness, "T2"), harness.dependencies)

    _, registry = harness.state_store.load("replay_loader_case")
    prior, current = registry.events[0].snapshot_history
    assert prior.collateral is None
    assert [conflict.field_path for conflict in prior.conflicts] == [
        "collateral.exists"
    ]
    assert not any(
        prior.field_presence[path]
        for path in prior.field_presence
        if path.startswith("collateral.")
        and path != "collateral.exists"
    )
    assert current.collateral is not None
    assert current.collateral.exists is True


def test_document_ai_before_conflict_quarantines_prior_exact_value(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_prior_structured_payment_only,
        document_extractor=BeforeAfterDocumentExtractor(),
        document_mode="fake",
    )

    run_replay(
        request(harness, "T2", reset_state=True),
        harness.dependencies,
    )

    _, registry = harness.state_store.load("replay_loader_case")
    event = registry.events[0]
    prior, current = event.snapshot_history
    assert prior.payment_date is None
    assert prior.conflicts[0].field_path == "payment_date"
    assert (
        prior.conflicts[0].document_candidate.source.source_submission_id
        == current.submission_id
    )
    assert current.payment_date == date(2026, 10, 1)
    result = harness.reporter.bundles[-1].results[0]
    f5 = next(signal for signal in result.signals if signal.code == "F5")
    assert f5.evaluation_status == "not_evaluated"
    assert (
        WarningCode.STRUCTURED_DOCUMENT_CONFLICT
        in result.warning_codes
    )


def test_document_ai_quarantines_both_structured_table_disagreements(
    tmp_path: Path,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_correction_document,
        document_extractor=BeforeAfterDocumentExtractor(),
        document_mode="fake",
    )

    run_replay(
        request(harness, "T2", reset_state=True),
        harness.dependencies,
    )

    _, registry = harness.state_store.load("replay_loader_case")
    prior, current = registry.events[0].snapshot_history
    assert prior.payment_date is None
    assert current.payment_date is None
    assert [conflict.field_path for conflict in prior.conflicts] == [
        "payment_date"
    ]
    assert [conflict.field_path for conflict in current.conflicts] == [
        "payment_date"
    ]
    result = harness.reporter.bundles[-1].results[0]
    f5 = next(signal for signal in result.signals if signal.code == "F5")
    assert f5.evaluation_status == "not_evaluated"
    assert (
        WarningCode.STRUCTURED_DOCUMENT_CONFLICT
        in result.warning_codes
    )


def test_later_document_before_keeps_existing_unresolved_conflict() -> None:
    snapshot = load_replay_case(
        CASE_SOURCE.parent,
        "replay_loader_case",
        "T1",
    ).cb_records[0]

    def document_result(before: str) -> DocumentExtractionResult:
        return DocumentExtractionResult(
            extraction=DocumentExtraction(
                submission_id="20260710000002",
                changed_fields=[
                    DocumentChangedField(
                        field="payment_date",
                        before=before,
                        after="2026-10-01",
                        source_page=2,
                        source_section=None,
                    )
                ],
            ),
            usable_changes=True,
            source="live",
        )

    conflicted = runner_module._apply_document_before(
        snapshot,
        document_result("2026-09-01"),
        source_submission_id="20260710000002",
    )
    retained = runner_module._apply_document_before(
        conflicted,
        document_result("2026-09-02"),
        source_submission_id="20260710000002",
    )

    assert retained.conflicts == conflicted.conflicts
    assert retained.payment_date is None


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
    assert failed.model_dump(mode="json")["failures"] == [
        {
            "schema_version": "1.0",
            "corp_code": "00126380",
            "submission_id": "20260710000002",
            "pipeline_step": "submission_processing",
            "error_code": "RUNTIME_ERROR",
        }
    ]
    published_run_log = yaml.safe_load(
        (Path(failed.output_path) / "run_log.json").read_text("utf-8")
    )
    assert published_run_log["failures"] == failed.model_dump(mode="json")[
        "failures"
    ]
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


def test_correction_depending_on_failed_same_stage_original_is_retried(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    independent_submission_id = "20260702000003"

    def dependent_stage_loader(
        cases_root: Path,
        case_id: str,
        stage: str,
    ) -> ReplayBundle:
        bundle = load_replay_case(cases_root, case_id, "T2")
        original_disclosure = bundle.disclosures[0]
        original_snapshot = bundle.cb_records[0]
        independent_disclosure = original_disclosure.model_copy(
            update={
                "submission_id": independent_submission_id,
                "corp_code": "00000002",
                "corp_name": "Example Two",
                "receipt_date": date(2026, 7, 2),
            }
        )
        independent_snapshot = original_snapshot.model_copy(
            update={
                "submission_id": independent_submission_id,
                "corp_code": "00000002",
                "receipt_date": date(2026, 7, 2),
                "sources": {
                    field: source.model_copy(
                        update={"source_submission_id": independent_submission_id}
                    )
                    for field, source in original_snapshot.sources.items()
                },
            }
        )
        expanded_stage = bundle.stage.model_copy(
            update={
                "visible_submission_ids": (
                    *bundle.stage.visible_submission_ids,
                    independent_submission_id,
                )
            }
        )
        expanded_manifest = bundle.manifest.model_copy(
            update={
                "stages": tuple(
                    expanded_stage if item.name == "T2" else item
                    for item in bundle.manifest.stages
                )
            }
        )
        return ReplayBundle.model_validate(
            bundle.model_copy(
                update={
                    "manifest": expanded_manifest,
                    "stage": expanded_stage,
                    "disclosures": (
                        *bundle.disclosures,
                        independent_disclosure,
                    ),
                    "cb_records": (
                        *bundle.cb_records,
                        independent_snapshot,
                    ),
                }
            ).model_dump(mode="python")
        )

    harness = make_harness(tmp_path, replay_loader=dependent_stage_loader)
    real_process = runner_module._process_new_submission
    original_attempts = 0

    def fail_original_once(**kwargs: Any) -> Any:
        nonlocal original_attempts
        disclosure = kwargs["disclosure"]
        if (
            disclosure.submission_id == "20260701000001"
            and original_attempts == 0
        ):
            original_attempts += 1
            raise RuntimeError("transient original failure")
        return real_process(**kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(
            runner_module,
            "_process_new_submission",
            fail_original_once,
        )
        first = run_replay(
            request(harness, "T2", reset_state=True),
            harness.dependencies,
        )

    first_state, first_registry = harness.state_store.load(
        "replay_loader_case"
    )
    assert first.run_status == "partial_success"
    assert first_state.processed_submission_ids == [independent_submission_id]
    assert [event.corp_code for event in first_registry.events] == ["00000002"]
    assert harness.reporter.bundles[-1].narratives == []

    second = run_replay(request(harness, "T2"), harness.dependencies)
    second_state, second_registry = harness.state_store.load(
        "replay_loader_case"
    )
    assert second.new_submissions_found == 2
    assert second_state.processed_submission_ids == [
        "20260701000001",
        independent_submission_id,
        "20260710000002",
    ]
    original_event = next(
        event for event in second_registry.events
        if event.corp_code == "00126380"
    )
    assert original_event.correction_count == 1


def test_existing_unique_event_match_wins_over_sparse_failed_predecessor(
    tmp_path: Path,
) -> None:
    harness = make_harness(tmp_path)
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )
    _, registry = harness.state_store.load("replay_loader_case")
    bundle = load_replay_case(CASE_SOURCE.parent, "replay_loader_case", "T2")
    correction_disclosure = bundle.disclosures[-1]
    correction_snapshot = bundle.cb_records[-1]
    failed_id = "20260630000000"
    failed_disclosure = bundle.disclosures[0].model_copy(
        update={
            "submission_id": failed_id,
            "receipt_date": date(2026, 6, 30),
        }
    )
    failed_snapshot = bundle.cb_records[0]
    presence = dict(failed_snapshot.field_presence)
    sources = dict(failed_snapshot.sources)
    raw_values = dict(failed_snapshot.raw_values)
    for field in ("board_decision_date", "bond_round"):
        presence[field] = False
        sources.pop(field, None)
        raw_values.pop(field, None)
    failed_snapshot = failed_snapshot.model_copy(
        update={
            "submission_id": failed_id,
            "receipt_date": date(2026, 6, 30),
            "board_decision_date": None,
            "bond_round": None,
            "field_presence": presence,
            "sources": {
                field: source.model_copy(
                    update={"source_submission_id": failed_id}
                )
                for field, source in sources.items()
            },
            "raw_values": raw_values,
        }
    )

    assert (
        runner_module._should_defer_correction(
            correction_disclosure,
            correction_snapshot,
            registry,
            [(failed_disclosure, failed_snapshot)],
        )
        is False
    )


def test_later_same_event_correction_waits_for_failed_correction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_two_corrections,
    )
    run_replay(
        request(harness, "T1", reset_state=True),
        harness.dependencies,
    )
    real_process = runner_module._process_new_submission

    def fail_first_correction(**kwargs: Any) -> Any:
        if (
            kwargs["disclosure"].submission_id
            == "20260710000002"
        ):
            raise RuntimeError("first correction failed")
        return real_process(**kwargs)

    with monkeypatch.context() as scoped:
        scoped.setattr(
            runner_module,
            "_process_new_submission",
            fail_first_correction,
        )
        first = run_replay(
            request(harness, "T2"),
            harness.dependencies,
        )

    state, registry = harness.state_store.load("replay_loader_case")
    assert first.run_status == "partial_success"
    assert state.processed_submission_ids == ["20260701000001"]
    assert registry.events[0].correction_count == 0

    second = run_replay(request(harness, "T2"), harness.dependencies)
    state, registry = harness.state_store.load("replay_loader_case")
    assert second.new_submissions_found == 2
    assert state.processed_submission_ids == [
        "20260701000001",
        "20260710000002",
        "20260710000003",
    ]
    assert registry.events[0].correction_count == 2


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


def test_committed_event_analysis_failure_is_reported_as_failed_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_two_distinct_events,
    )
    run_replay(
        request(harness, "T2", reset_state=True),
        harness.dependencies,
    )
    real_analyse_event = runner_module._analyse_event

    def fail_one_committed_event(**kwargs: Any) -> Any:
        if kwargs["event"].latest_submission_id == "20260701000001":
            raise RuntimeError("committed event failed")
        return real_analyse_event(**kwargs)

    monkeypatch.setattr(
        runner_module,
        "_analyse_event",
        fail_one_committed_event,
    )
    result = run_replay(request(harness, "T2"), harness.dependencies)
    reporting_bundle = harness.reporter.bundles[-1]
    portfolio = reporting_bundle.portfolio_analyses[0]
    failed_metric = next(
        metric
        for metric in portfolio.metrics
        if metric.metric_code == "data_failed_count"
    )

    assert result.run_status == "partial_success"
    assert len(result.failures) == 1
    assert len(reporting_bundle.results) == 2
    failed_result = next(
        item
        for item in reporting_bundle.results
        if item.data_quality == "FAILED"
    )
    assert failed_result.review_priority == "INFO"
    assert portfolio.event_count == 2
    assert failed_metric.count == 1
    assert len(failed_metric.event_ids) == 1
    assert result.companies_partial == 1
    assert result.companies_failed == 0


def test_company_with_only_failed_results_is_counted_failed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    harness = make_harness(
        tmp_path,
        replay_loader=_loader_with_two_company_events,
    )
    run_replay(
        request(harness, "T2", reset_state=True),
        harness.dependencies,
    )
    real_analyse_event = runner_module._analyse_event

    def fail_first_company(**kwargs: Any) -> Any:
        if kwargs["event"].corp_code == "00126380":
            raise RuntimeError("committed company failed")
        return real_analyse_event(**kwargs)

    monkeypatch.setattr(
        runner_module,
        "_analyse_event",
        fail_first_company,
    )

    result = run_replay(request(harness, "T2"), harness.dependencies)

    assert result.companies_succeeded == 6
    assert result.companies_partial == 1
    assert result.companies_failed == 1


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
    second_bundle = harness.reporter.bundles[-1]
    second_portfolio = second_bundle.portfolio_analyses[0]
    third = run_replay(request(harness, "T2"), harness.dependencies)
    state, registry = harness.state_store.load("replay_loader_case")

    assert second.run_status == "partial_success"
    assert WarningCode.UNMATCHED_CORRECTION in second.warnings
    assert second.companies_partial == 1
    assert second.events_processed == 0
    assert second_portfolio.submission_count == 2
    assert second_portfolio.correction_submission_count == 1
    assert second_portfolio.event_count == 1
    correction_metric = next(
        metric
        for metric in second_portfolio.metrics
        if metric.metric_code == "correction_submission_count"
    )
    assert correction_metric.evidence_ids
    assert any(
        record.evidence_id in correction_metric.evidence_ids
        and record.claim_code
        == "PORTFOLIO_CORRECTION_SUBMISSION"
        and record.event_id is None
        for record in second_bundle.evidence
    )
    eventless_correction = next(
        record
        for record in second_bundle.evidence
        if record.claim_code
        == "PORTFOLIO_CORRECTION_SUBMISSION"
        and record.event_id is None
    )
    reclassified_evidence = [
        record.model_copy(
            update={"claim_code": "PORTFOLIO_SUBMISSION"}
        )
        if record.evidence_id == eventless_correction.evidence_id
        else record
        for record in second_bundle.evidence
    ]
    lowered_metrics = [
        metric.model_copy(update={"count": 0, "evidence_ids": []})
        if metric.metric_code == "correction_submission_count"
        else metric
        for metric in second_portfolio.metrics
    ]
    with pytest.raises(
        OutputValidationError,
        match="canonical identity|malformed portfolio submission",
    ):
        validate_reporting_bundle(
            second_bundle.model_copy(
                update={
                    "evidence": reclassified_evidence,
                    "portfolio_analyses": [
                        second_portfolio.model_copy(
                            update={
                                "correction_submission_count": 0,
                                "metrics": lowered_metrics,
                            }
                        )
                    ],
                }
            )
        )
    original_source = next(
        record
        for record in second_bundle.evidence
        if record.claim_code == "PORTFOLIO_SUBMISSION"
    )
    fabricated_submission_id = "20260101009999"
    rewritten_evidence = [
        record.model_copy(
            update={
                "submission_id": fabricated_submission_id,
                "source_submission_id": fabricated_submission_id,
                "normalized_value": fabricated_submission_id,
            }
        )
        if record.evidence_id == original_source.evidence_id
        else record
        for record in second_bundle.evidence
    ]
    with pytest.raises(OutputValidationError, match="canonical identity"):
        validate_reporting_bundle(
            second_bundle.model_copy(
                update={"evidence": rewritten_evidence}
            )
        )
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
